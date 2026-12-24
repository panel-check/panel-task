import argparse
import csv
import html
import re
import sys
import time
import requests
import guard
BASE = 'https://portaltramites.inpi.gob.ar'
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36', 'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8', 'Accept-Language': 'es-AR,es;q=0.9'}
RE_GESTION = re.compile('GESTION DEL TRAMITE.*?</h4>\\s*</div>\\s*<div[^>]*>(.*?)</div>\\s*</div>\\s*</div>', re.S)
RE_CARACTER = re.compile('CARACTER\\s*:?\\s*</label>|CARACTER\\s*:', re.S)
RE_CARACTER_SPAN = re.compile('CARACTER\\s*:?\\s*<span[^>]*>(.*?)</span>', re.S)
RE_CUIT_SPAN = re.compile('CUIT\\s*:?\\s*(?:<span[^>]*>)?\\s*([\\d.\\-]{6,})', re.S)
RE_CLASE_SPAN = re.compile('<label[^>]*>\\s*CLASE\\s*:\\s*<span[^>]*>\\s*(\\d{1,2})\\s*</span>', re.S)

def clase_de_pagina(pagina: str) -> int | None:
    m = RE_CLASE_SPAN.search(pagina)
    return int(m.group(1)) if m else None
RE_TITULAR_NOMBRE = re.compile('NOMBRE\\s*:?\\s*(?:<span[^>]*>)?\\s*([^<%]+?)\\s*[\\d.,]+\\s*%')
_CORTE_TITULAR = re.compile('\\s+(?:DOMICILIO|CODIGO POSTAL|C[ÓO]DIGO POSTAL|PAIS|PA[ÍI]S|TIPO DOC|NUMERO|N[ÚU]MERO|GENERO|G[ÉE]NERO|CUIT|EMAIL|PORCENTAJE|ESTADO CIVIL|LOCALIDAD)\\b.*$', re.S)

def limpiar_titular(valor: str | None) -> str | None:
    if not valor:
        return None
    v = html.unescape(valor).replace('\xa0', ' ')
    v = _CORTE_TITULAR.sub('', v)
    v = re.sub('\\s+', ' ', v).strip(' -:;,')
    if not v or re.fullmatch('[\\d.\\- ]+', v):
        return None
    return v[:200]

def titular_de_pagina(html: str) -> str | None:
    nombres = []
    for m in RE_TITULAR_NOMBRE.finditer(html):
        n = limpiar_titular(m.group(1))
        if n and n not in nombres:
            nombres.append(n)
    return ' / '.join(nombres) if nombres else None

def crear_sesion() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    import guard
    guard.instalar(s)
    try:
        s.get(f'{BASE}/MarcasConsultas/Grilla', timeout=30)
    except requests.RequestException as e:
        print(f'  aviso: no se pudo pre-cargar sesión ({e})', file=sys.stderr)
    return s

def _get_con_reintentos(fn, intentos: int=3, espera: int=5):
    ultimo_error = None
    for i in range(intentos):
        try:
            return fn()
        except requests.RequestException as e:
            ultimo_error = e
            if i < intentos - 1:
                time.sleep(espera * 2 ** i)
    raise ultimo_error

def buscar_archivos_grilla(s: requests.Session, acta: str, timeout: int=30) -> list[dict]:
    r_gd = _get_con_reintentos(lambda: s.post(f'{BASE}/Home/GrillaDigital', headers={'Referer': f'{BASE}/MarcasConsultas/Resultado'}, data={'fname': f'1-{acta}'}, timeout=timeout))
    if 'Web Page Blocked' in r_gd.text or 'Attack ID' in r_gd.text:
        return []
    r_archivos = _get_con_reintentos(lambda: s.post(f'{BASE}/Home/GrillaDigitales', headers={'Referer': f'{BASE}/Home/GrillaDigital', 'X-Requested-With': 'XMLHttpRequest'}, data={'acta': acta, 'limit': 50, 'offset': 0, 'direccion': 1}, timeout=timeout))
    try:
        return r_archivos.json().get('rows', [])
    except ValueError:
        return []
TERMINOS_OPOSICION = ('OPO', 'VISTA', 'OPOSICION', 'OPOSICIÓN')

def _es_oposicion_de_tercero(fila: dict) -> bool:
    indice = (fila.get('Indice') or '').upper()
    referencia = (fila.get('Referencia') or '').upper()
    return 'OPO' in indice or 'OPO' in referencia

def buscar_fila_oposicion(archivos: list[dict], fecha_publicacion: str | None=None) -> dict | None:
    primera = None
    for a in archivos:
        indice = (a.get('Indice') or '').upper()
        referencia = (a.get('Referencia') or '').upper()
        if not any((t in indice or t in referencia for t in TERMINOS_OPOSICION)):
            continue
        if fecha_publicacion:
            fecha_fila = _parsear_fecha_grilla(a.get('Fecha') or '')
            if not fecha_fila or fecha_fila < fecha_publicacion:
                continue
        if _es_oposicion_de_tercero(a):
            return a
        if primera is None:
            primera = a
    return primera
TERMINOS_REPRESENTACION_POSTERIOR = ('PODER', 'RATIFICA')

def buscar_fila_representacion_posterior(archivos: list[dict], fecha_desde: str | None) -> dict | None:
    for a in archivos:
        indice = (a.get('Indice') or '').upper()
        referencia = (a.get('Referencia') or '').upper()
        if not any((t in indice or t in referencia for t in TERMINOS_REPRESENTACION_POSTERIOR)):
            continue
        if fecha_desde:
            fecha_fila = _parsear_fecha_grilla(a.get('Fecha') or '')
            if not fecha_fila or fecha_fila < fecha_desde:
                continue
        return a
    return None

def detectar_oposicion(archivos: list[dict], fecha_publicacion: str | None=None) -> tuple[bool, str]:
    a = buscar_fila_oposicion(archivos, fecha_publicacion)
    if not a:
        return (False, '')
    detalle = f"{a.get('Fecha', '')} - {a.get('Indice', '')} - {a.get('Referencia', '')}"
    return (True, detalle)
RE_OPONENTE_NOMBRE = re.compile('OPONENTE NOMBRE:\\s*(.+?)\\s*G[ÉE]NERO:')
RE_OPONENTE_DOC = re.compile('TIPO DOC:\\s*(\\S+)\\s+NUMERO:\\s*(\\S+)\\s+CUIT:\\s*(\\d+)')
RE_FUNDAMENTO = re.compile('FUNDAMENTO:\\s*(.+?)\\s*NOMBRE DE LA MARCA A LA QUE SE OPONE:', re.S)
RE_ACTA_CITADA = re.compile('ACTAS?\\s+N[°ºo]\\.?\\s*(\\d{5,8})', re.IGNORECASE)
RE_GRUPO_ACTAS = re.compile('ACTAS?\\s+N[°ºo]\\.?\\s*\\d{5,8}\\s*\\(clase[^)]*\\)(?:\\s*[,y]\\s*\\d{5,8}\\s*\\(clase[^)]*\\))*', re.IGNORECASE)
RE_NUMERO_EN_GRUPO_ACTAS = re.compile('(\\d{5,8})\\s*\\(clase', re.IGNORECASE)
RE_ACTA_REFERENCIA = re.compile('actas?\\s+de\\s+referencia\\s*(\\d{5,8}(?:\\s*[,y]\\s*\\d{5,8})*)', re.IGNORECASE)
RE_MARCA_OPONENTE_COMILLAS = re.compile('["“]([^"”]{2,60})["”]\\s*Nro\\.?\\s*([\\d.]{4,})')
RE_MARCA_OPONENTE_REG = re.compile('\\b([A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑ0-9]*(?:\\s+[A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑ0-9]*){0,4})\\s+Reg\\.?\\s*Nr\\.?\\s*([\\d.]{4,})')
RE_MARCA_OPONENTE_REGISTROS = re.compile('["“]([^"”]{2,60})["”][^"0-9]{0,40}?Registro?s?\\.?\\s*N?[°ºo]?\\.?\\s*([\\d.]{4,})', re.IGNORECASE)

def parsear_marca_oponente(fundamento: str, acta_propia: str | None=None) -> dict:
    if not fundamento:
        return {}
    actas = []
    for m in RE_ACTA_CITADA.finditer(fundamento):
        acta = m.group(1)
        if acta != acta_propia and acta not in actas:
            actas.append(acta)
    for grupo in RE_GRUPO_ACTAS.finditer(fundamento):
        for m in RE_NUMERO_EN_GRUPO_ACTAS.finditer(grupo.group(0)):
            acta = m.group(1)
            if acta != acta_propia and acta not in actas:
                actas.append(acta)
    m_ref = RE_ACTA_REFERENCIA.search(fundamento)
    if m_ref:
        for acta in re.findall('\\d{5,8}', m_ref.group(1)):
            if acta != acta_propia and acta not in actas:
                actas.append(acta)
    if actas:
        return {'actas_marca_oponente': ','.join(actas)}
    m = RE_MARCA_OPONENTE_COMILLAS.search(fundamento) or RE_MARCA_OPONENTE_REG.search(fundamento) or RE_MARCA_OPONENTE_REGISTROS.search(fundamento)
    if m:
        return {'marca_oponente_denominacion': m.group(1).strip(), 'marca_oponente_numero_registro': m.group(2).replace('.', '')}
    return {}

def parsear_formulario_oposicion(texto: str, acta_propia: str | None=None) -> dict:
    resultado: dict = {}
    m = RE_OPONENTE_NOMBRE.search(texto)
    if m:
        resultado['oponente_nombre'] = m.group(1).strip()
    m = RE_OPONENTE_DOC.search(texto)
    if m:
        resultado['oponente_tipo_doc'] = m.group(1)
        resultado['oponente_numero_doc'] = m.group(2)
        resultado['oponente_cuit'] = m.group(3)
    m = RE_FUNDAMENTO.search(texto)
    if m:
        fundamento = m.group(1).strip()
        resultado['fundamento_oposicion'] = fundamento
        resultado.update(parsear_marca_oponente(fundamento, acta_propia))
    return resultado

def buscar_marca_por_denominacion(s: 'requests.Session', denominacion: str, clase: str='', timeout: int=30) -> list:
    try:
        s.get(f'{BASE}/marcasconsultas/busqueda/?Cod_Funcion=NQA0ADE', timeout=timeout)
    except requests.RequestException:
        pass
    payload = {'Tipo_Resolucion': '', 'Clase': str(clase or ''), 'TipoBusquedaDenominacion': '1', 'Denominacion': denominacion, 'Titular': '', 'TipoBusquedaTitular': '0', 'Fecha_IngresoDesde': '', 'Fecha_IngresoHasta': '', 'Fecha_ResolucionDesde': '', 'Fecha_ResolucionHasta': '', 'vigentes': False, 'limit': 20, 'offset': 0}
    try:
        r = _get_con_reintentos(lambda: s.post(f'{BASE}/MarcasConsultas/GrillaMarcasAvanzada', json=payload, headers={'Referer': f'{BASE}/marcasconsultas/busqueda/?Cod_Funcion=NQA0ADE', 'X-Requested-With': 'XMLHttpRequest'}, timeout=timeout))
        data = r.json()
    except (requests.RequestException, ValueError):
        return []
    return [{'acta': str(row.get('Acta', '')).strip(), 'denominacion': str(row.get('Denominacion', '')).strip(), 'clase': row.get('Clase'), 'numero_resolucion': str(row.get('Numero_Resolucion') or '').strip()} for row in (data.get('rows') or [])[:20]]

def resolver_marca_oponente(s: 'requests.Session', detalle: dict) -> dict:
    denominacion = detalle.get('marca_oponente_denominacion')
    numero = detalle.get('marca_oponente_numero_registro')
    if not denominacion or not numero or detalle.get('actas_marca_oponente'):
        return detalle
    candidatos_denominacion = [denominacion, re.sub('\\s+', '', denominacion)]
    for candidato in candidatos_denominacion:
        filas = buscar_marca_por_denominacion(s, candidato)
        coincidencias = [f for f in filas if f.get('numero_resolucion') and f['numero_resolucion'].replace('.', '') == numero]
        if len(coincidencias) == 1:
            nuevo = dict(detalle)
            nuevo.pop('marca_oponente_denominacion', None)
            nuevo.pop('marca_oponente_numero_registro', None)
            nuevo['actas_marca_oponente'] = coincidencias[0]['acta']
            return nuevo
    return detalle

def descargar_formulario_oposicion(s: 'requests.Session', archivos: list[dict], fila_opo: dict, acta_propia: str | None=None, timeout: int=30) -> dict:
    fecha_fila = fila_opo.get('Fecha') or ''
    dia_opo = _parsear_fecha_grilla(fecha_fila)
    if not dia_opo:
        return {}
    candidatos = []
    for a in archivos:
        if a.get('Indice') != 'Formulario':
            continue
        dia_f = _parsear_fecha_grilla(a.get('Fecha') or '')
        if dia_f and dia_f >= dia_opo:
            candidatos.append((dia_f, a))
    if not candidatos:
        return {}
    formulario = min(candidatos, key=lambda par: par[0])[1]
    id_doc = formulario.get('id_Documento_encriptado')
    ruta = formulario.get('ruta') or ''
    if not id_doc or not ruta:
        return {}
    nombre_archivo = ruta.rsplit('/', 1)[-1]
    try:
        r_pdf = _get_con_reintentos(lambda: s.get(f'{BASE}/Home/edmsxidd', params={'id': id_doc, 'nombre': nombre_archivo}, headers={'Referer': f'{BASE}/Home/GrillaDigital'}, timeout=timeout))
        if r_pdf.headers.get('Content-Type', '').lower() != 'application/pdf':
            return {}
        import io
        import pdfplumber
        with pdfplumber.open(io.BytesIO(r_pdf.content)) as pdf:
            texto = '\n'.join((p.extract_text() or '' for p in pdf.pages))
    except Exception:
        return {}
    texto_plano = re.sub('\\s+', ' ', texto).strip()
    detalle = parsear_formulario_oposicion(texto_plano, acta_propia)
    return resolver_marca_oponente(s, detalle)
RE_FECHA_DOTNET = re.compile('Date\\((-?\\d+)')

def _parsear_fecha_grilla(valor: str) -> str | None:
    m_dotnet = RE_FECHA_DOTNET.search(valor)
    if m_dotnet:
        try:
            import datetime as _dt
            ms = int(m_dotnet.group(1))
            return _dt.datetime.fromtimestamp(ms / 1000, tz=_dt.timezone.utc).date().isoformat()
        except (ValueError, OverflowError, OSError):
            return None
    m_ddmmyyyy = re.match('^(\\d{1,2})/(\\d{1,2})/(\\d{4})$', valor.strip())
    if not m_ddmmyyyy:
        return None
    d, m, y = m_ddmmyyyy.groups()
    return f'{y}-{m.zfill(2)}-{d.zfill(2)}'

def fecha_publicacion_de_archivos(archivos: list[dict]) -> str | None:
    fila = next((a for a in archivos if a.get('Indice') == 'Hoja Publicacion'), None)
    if not fila or not fila.get('Fecha'):
        return None
    return _parsear_fecha_grilla(fila['Fecha'])
RE_RESOLUCION_BLOQUE = re.compile('RESOLUCI\\wN.*?(?=DICT\\wMENES|$)', re.S)
RE_TIPO_RESOLUCION = re.compile('TIPO\\s*:?\\s*(?:<span[^>]*>)?\\s*([^<\\n]+?)(?=\\s+[A-ZÁÉÍÓÚÑ]{2,}\\s*:|\\s*<|\\n|$)')
RE_DISPOSICION = re.compile('DISPOSICION\\s*:?\\s*(?:<span[^>]*>)?\\s*Fecha\\s*:?\\s*(?:</span>)?\\s*(?:<span[^>]*>)?\\s*([\\d/]+)\\s*(?:</span>)?\\s*(?:<span[^>]*>)?\\s*-\\s*Numero\\s*:?\\s*(?:</span>)?\\s*(?:<span[^>]*>)?\\s*([^\\s<]+)', re.S)
RE_VENCE = re.compile('VENCE\\s*:?\\s*(?:<span[^>]*>)?\\s*([\\d/]+)')

def _fecha_ddmmyyyy_a_iso(valor: str) -> str | None:
    m = re.match('^(\\d{1,2})/(\\d{1,2})/(\\d{4})', valor.strip())
    if not m:
        return None
    d, mes, anio = m.groups()
    return f'{anio}-{mes.zfill(2)}-{d.zfill(2)}'

def parsear_resolucion(texto_pagina: str) -> dict:
    resultado = {'estado_tramite': None, 'fecha_concesion': None, 'numero_disposicion': None, 'fecha_vencimiento_marca': None}
    m_bloque = RE_RESOLUCION_BLOQUE.search(texto_pagina)
    if not m_bloque:
        return resultado
    bloque = m_bloque.group(0)
    m_tipo = RE_TIPO_RESOLUCION.search(bloque)
    if m_tipo:
        resultado['estado_tramite'] = re.sub('\\s+', ' ', m_tipo.group(1)).strip()
    m_disp = RE_DISPOSICION.search(bloque)
    if m_disp:
        resultado['fecha_concesion'] = _fecha_ddmmyyyy_a_iso(m_disp.group(1))
        resultado['numero_disposicion'] = m_disp.group(2).strip()
    m_vence = RE_VENCE.search(bloque)
    if m_vence:
        resultado['fecha_vencimiento_marca'] = _fecha_ddmmyyyy_a_iso(m_vence.group(1))
    return resultado

def consultar_resolucion(s: requests.Session, acta: str, timeout: int=30) -> dict:
    resultado = {'estado_tramite': None, 'fecha_concesion': None, 'numero_disposicion': None, 'fecha_vencimiento_marca': None, 'bloqueado': False, 'leido': False}
    r = _get_con_reintentos(lambda: s.post(f'{BASE}/MarcasConsultas/Resultado', headers={'Referer': f'{BASE}/MarcasConsultas/Grilla'}, data={'acta': acta}, timeout=timeout))
    if 'Web Page Blocked' in r.text or 'Attack ID' in r.text:
        resultado['bloqueado'] = True
        return resultado
    resultado['leido'] = 'GESTION DEL TRAMITE' in r.text or 'TITULARIDAD' in r.text
    if resultado['leido']:
        resultado.update(parsear_resolucion(r.text))
    return resultado

def existe_expediente(s: requests.Session, acta: str, timeout: int=30) -> tuple[bool | None, str]:
    try:
        r = _get_con_reintentos(lambda: s.post(f'{BASE}/MarcasConsultas/Resultado', headers={'Referer': f'{BASE}/MarcasConsultas/Grilla'}, data={'acta': acta}, timeout=timeout))
    except requests.RequestException as e:
        print(f'  acta {acta}: INPI no contestó ({type(e).__name__})')
        return (None, '')
    if 'Web Page Blocked' in r.text or 'Attack ID' in r.text:
        return (None, r.text)
    if 'GESTION DEL TRAMITE' in r.text or 'TITULARIDAD' in r.text:
        return (True, r.text)
    if 'Marca no encontrada' in r.text:
        return (False, r.text)
    return (None, r.text)
TIPOS_MARCA_INVERSO = {'DENOMINATIVA': 'D', 'MIXTA': 'M', 'FIGURATIVA': 'F', 'TRIDIMENSIONAL': 'T'}

def _texto_sin_tags(fragmento: str) -> str:
    texto = re.sub('<[^>]+>', ' ', fragmento)
    texto = html.unescape(texto).replace('\xa0', ' ')
    return re.sub('\\s+', ' ', texto).strip()

def _bloque_seccion(pagina: str, nombre: str) -> str:
    patron = re.compile(re.escape(nombre) + '.*?</h4>\\s*</div>\\s*<div[^>]*>(.*?)</div>\\s*</div>\\s*</div>', re.S)
    matches = patron.findall(pagina)
    return _texto_sin_tags(matches[-1]) if matches else ''

def _denominacion_valida(valor: str | None) -> str | None:
    if not valor:
        return None
    v = re.sub('\\s+', ' ', valor).strip(' -:;,')
    if not v or re.match('^(TIPO DE MARCA|CLASE|FECHA|TITULAR|NOMBRE)\\b', v, re.I):
        return None
    return v[:300]

def datos_generales_de_pagina(pagina: str) -> dict:
    out = {'denominacion': None, 'tipo': None, 'fecha_presentacion': None}
    bloque = _bloque_seccion(pagina, 'DATOS GENERALES')
    if not bloque:
        bloque = _texto_sin_tags(pagina)
    m_denom = re.search('DENOMINACI[ÓO]N\\s*:\\s*(.*?)\\s*TIPO DE MARCA\\s*:', bloque, re.I)
    if m_denom:
        out['denominacion'] = _denominacion_valida(m_denom.group(1))
    m_tipo = re.search('TIPO DE MARCA\\s*:\\s*(Denominativa|Mixta|Figurativa|Tridimensional)', bloque, re.I)
    if m_tipo:
        out['tipo'] = TIPOS_MARCA_INVERSO.get(m_tipo.group(1).upper())
    for texto in (bloque, _texto_sin_tags(pagina)):
        m_pres = re.search('PRESENTACI[ÓO]N\\s*:\\s*(\\d{1,2}/\\d{1,2}/\\d{4})', texto, re.I)
        if m_pres:
            out['fecha_presentacion'] = _fecha_ddmmyyyy_a_iso(m_pres.group(1))
            break
    return out

def datos_generales_de_formulario(texto: str) -> dict:
    out = {'denominacion': None, 'tipo': None, 'fecha_presentacion': None}
    m_denom = re.search('DENOMINACI[ÓO]N[ \\t]*:[ \\t]*([^\\n]*)', texto)
    if m_denom:
        out['denominacion'] = _denominacion_valida(m_denom.group(1))
    m_tipo = re.search('TIPO DE MARCA\\s*:\\s*([A-Z])', texto)
    if m_tipo:
        out['tipo'] = m_tipo.group(1)
    return out

def denominacion_por_webservice(cuit: str | None, acta: str) -> str | None:
    if not cuit:
        return None
    try:
        from batch_fill import consultar_cuit
        for fila in consultar_cuit(cuit, timeout=40, reintentos=1):
            if str(fila.get('Acta', '')).strip() == str(acta):
                return _denominacion_valida(fila.get('Denominacion'))
    except Exception as e:
        print(f'  acta {acta}: webservice por CUIT falló ({e})', file=sys.stderr)
    return None

def _agente_de_bloque(bloque_gestion: str) -> dict:
    texto = _texto_sin_tags(bloque_gestion)
    m = re.search('AGENTE\\s*:?\\s*(.*?)(?=\\s+CARACTER\\b|\\s+[A-ZÁÉÍÓÚÑ]{3,}\\s*:|$)', texto)
    agente = re.sub('\\s+', ' ', m.group(1)).strip() if m else ''
    matricula = ''
    m_mat = re.match('^(\\d+)\\b', agente)
    if m_mat and int(m_mat.group(1)) > 0:
        matricula = m_mat.group(1)
    if not matricula:
        m_alt = re.search('MAT(?:R[IÍ]CULA)?\\.?\\s*(?:N[°ºo]\\.?)?\\s*:?\\s*(\\d{2,7})', agente, re.I)
        if m_alt:
            matricula = m_alt.group(1)
    return {'agente': agente, 'matricula_agente': matricula}

def revisar_acta(s: requests.Session, acta: str, timeout: int=30, html_previo: str | None=None) -> dict:
    resultado = {'caracter': None, 'es_lead': None, 'email': '', 'email_apoderado': '', 'motivo_sin_email': '', 'fecha_publicacion': None, 'estado_tramite': None, 'fecha_concesion': None, 'numero_disposicion': None, 'fecha_vencimiento_marca': None, 'denominacion_formulario': None, 'tipo_formulario': None, 'titular_formulario': None, 'fecha_presentacion_formulario': None, 'clase': None, 'agente_inpi': '', 'matricula_agente_inpi': ''}
    try:
        if html_previo is not None:
            texto_pagina = html_previo
        else:
            r = _get_con_reintentos(lambda: s.post(f'{BASE}/MarcasConsultas/Resultado', headers={'Referer': f'{BASE}/MarcasConsultas/Grilla'}, data={'acta': acta}, timeout=timeout))
            texto_pagina = r.text
        if 'Web Page Blocked' in texto_pagina or 'Attack ID' in texto_pagina:
            print(f'  acta {acta}: bloqueado por el WAF de INPI (no se pudo verificar)', file=sys.stderr)
            resultado['motivo_sin_email'] = 'bloqueado por el WAF de INPI al consultar el expediente'
            return resultado
        m_gestion = RE_GESTION.search(texto_pagina)
        bloque_gestion = m_gestion.group(1) if m_gestion else texto_pagina
        m_caracter = RE_CARACTER_SPAN.search(bloque_gestion)
        if m_caracter:
            caracter = re.sub('\\s+', ' ', m_caracter.group(1)).strip()
        else:
            caracter = ''
        resultado['caracter'] = caracter
        resultado['es_lead'] = caracter == ''
        _ag = _agente_de_bloque(bloque_gestion)
        resultado['agente_inpi'], resultado['matricula_agente_inpi'] = (_ag['agente'], _ag['matricula_agente'])
        m_cuit = RE_CUIT_SPAN.search(texto_pagina)
        if m_cuit:
            cuit_encontrado = re.sub('[^\\d]', '', m_cuit.group(1))
            if len(cuit_encontrado) in (10, 11):
                resultado['cuit'] = cuit_encontrado
        resultado['clase'] = clase_de_pagina(texto_pagina)
        resultado['titular_formulario'] = titular_de_pagina(texto_pagina)
        dg = datos_generales_de_pagina(texto_pagina)
        resultado['denominacion_formulario'] = dg['denominacion']
        resultado['tipo_formulario'] = dg['tipo']
        resultado['fecha_presentacion_formulario'] = dg['fecha_presentacion']
        resultado.update(parsear_resolucion(texto_pagina))
        if not resultado['es_lead']:
            return resultado
        archivos = buscar_archivos_grilla(s, acta, timeout=timeout)
        if not archivos:
            resultado['motivo_sin_email'] = 'bloqueado por el WAF de INPI al abrir Grilla Digital'
            return resultado
        resultado['fecha_publicacion'] = fecha_publicacion_de_archivos(archivos)
        resultado['tuvo_oposicion'], resultado['detalle_oposicion'] = detectar_oposicion(archivos, resultado['fecha_publicacion'])
        import io
        import pdfplumber
        formularios = [a for a in archivos if a.get('Indice') == 'Formulario']
        if not formularios:
            resultado['motivo_sin_email'] = 'el expediente no tiene un archivo Formulario en Grilla Digital'
            return resultado
        motivo_formulario = 'el Formulario no tiene el campo EMAIL completo'
        for formulario in reversed(formularios):
            id_doc = formulario['id_Documento_encriptado']
            nombre_archivo = formulario['ruta'].rsplit('/', 1)[-1]
            try:
                r_pdf = _get_con_reintentos(lambda: s.get(f'{BASE}/Home/edmsxidd', params={'id': id_doc, 'nombre': nombre_archivo}, headers={'Referer': f'{BASE}/Home/GrillaDigital'}, timeout=timeout))
            except Exception:
                continue
            if r_pdf.headers.get('Content-Type', '').lower() != 'application/pdf':
                motivo_formulario = 'no se pudo descargar el PDF del Formulario'
                continue
            with pdfplumber.open(io.BytesIO(r_pdf.content)) as pdf:
                texto = '\n'.join((p.extract_text() or '' for p in pdf.pages))
            dg_form = datos_generales_de_formulario(texto)
            for campo, clave in (('denominacion', 'denominacion_formulario'), ('tipo', 'tipo_formulario'), ('fecha_presentacion', 'fecha_presentacion_formulario')):
                if not resultado[clave] and dg_form[campo]:
                    resultado[clave] = dg_form[campo]
            m_email = re.search('EMAIL\\s*:?\\s*([\\w.+-]+@[\\w-]+\\.[\\w.-]+)', texto)
            if m_email:
                resultado['email'] = m_email.group(1)
                m_email_apoderado = re.search('REPRESENTACION.*?EMAIL\\s*:?\\s*([\\w.+-]+@[\\w-]+\\.[\\w.-]+)', texto, re.S)
                if m_email_apoderado:
                    resultado['email_apoderado'] = m_email_apoderado.group(1)
                if not resultado['titular_formulario']:
                    m_titular = re.search('TITULARIDAD.*?NOMBRE[ \\t]*:[ \\t]*([^\\n]+)', texto, re.S)
                    if m_titular:
                        resultado['titular_formulario'] = limpiar_titular(m_titular.group(1))
                break
        if not resultado['email']:
            resultado['motivo_sin_email'] = motivo_formulario
        if not resultado['denominacion_formulario'] and resultado.get('cuit'):
            resultado['denominacion_formulario'] = denominacion_por_webservice(resultado['cuit'], acta)
    except Exception as e:
        print(f'  acta {acta}: error ({e})', file=sys.stderr)
        resultado['caracter'] = None
        resultado['es_lead'] = None
        resultado['motivo_sin_email'] = f'error de conexión al consultar INPI: {e}'
    return resultado

def calcular_lead_score(row: dict) -> int:
    score = 0
    matricula = (row.get('matricula_agente') or '').strip()
    caracter = row.get('caracter')
    es_lead = row.get('es_lead')
    if matricula == '' or matricula == 'Part.':
        score += 50
    if es_lead is True:
        score += 50
    elif es_lead is False:
        score -= 100
    if row.get('email'):
        score += 20
    return score

def marcar_con_agente_por_matricula(row: dict) -> bool:
    matricula = (row.get('matricula_agente') or '').strip()
    if matricula in ('', 'Part.'):
        return False
    if row.get('es_lead') not in (None, ''):
        return False
    row['caracter'] = f'Agente (matrícula {matricula})'
    row['es_lead'] = False
    row['lead_score'] = calcular_lead_score(row)
    return True

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--in', dest='in_path', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--limit', type=int, default=None)
    ap.add_argument('--delay', type=float, default=1.5)
    ap.add_argument('--max-minutes', type=float, default=None)
    args = ap.parse_args()
    with open(args.in_path, encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    candidatas = [r for r in rows if (r.get('matricula_agente') or '').strip() in ('', 'Part.')]
    if args.limit:
        candidatas = candidatas[:args.limit]
    print(f"Actas candidatas a revisar (sin matrícula o 'Part.'): {len(candidatas)}")
    s = crear_sesion()
    inicio = time.time()
    for i, row in enumerate(candidatas, 1):
        sin_tiempo = bool(args.max_minutes) and (time.time() - inicio) / 60 >= args.max_minutes
        if sin_tiempo or guard.debe_cortar():
            pendientes = candidatas[i - 1:]
            motivo = 'se agotó el tiempo de la corrida' if sin_tiempo else 'INPI bloqueó consultas seguidas y se cortó la corrida'
            for r in pendientes:
                r['motivo_sin_email'] = f'sin verificar: {motivo} (se reintenta sola)'
                r['lead_score'] = calcular_lead_score(r)
            print(f'\nAVISO: {motivo}; quedan {len(pendientes)} de {len(candidatas)} actas sin verificar (las retoma reintentar_sin_verificar).', flush=True)
            break
        info = revisar_acta(s, row['acta'])
        if info.get('clase') is None:
            info.pop('clase', None)
        row.update(info)
        row['lead_score'] = calcular_lead_score(row)
        print(f"  [{i}/{len(candidatas)}] acta {row['acta']}: caracter={info['caracter']!r} es_lead={info['es_lead']} email={('sí' if info['email'] else 'no')}", flush=True)
        time.sleep(args.delay)
    for row in rows:
        marcar_con_agente_por_matricula(row)
    for row in rows:
        row.setdefault('caracter', '')
        row.setdefault('es_lead', '')
        row.setdefault('email', '')
        row.setdefault('email_apoderado', '')
        row.setdefault('motivo_sin_email', '')
        row.setdefault('fecha_publicacion', '')
        row.setdefault('tuvo_oposicion', '')
        row.setdefault('detalle_oposicion', '')
        row.setdefault('estado_tramite', '')
        row.setdefault('fecha_concesion', '')
        row.setdefault('numero_disposicion', '')
        row.setdefault('fecha_vencimiento_marca', '')
        row.setdefault('lead_score', row.get('lead_score', 0))
    fieldnames = list(dict.fromkeys((k for row in rows for k in row.keys())))
    with open(args.out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, restval='')
        w.writeheader()
        w.writerows(rows)
    leads = sum((1 for r in rows if r.get('es_lead') is True or r.get('es_lead') == 'True'))
    no_verificados = sum((1 for r in rows if r.get('es_lead') is None))
    print(f'\nLeads confirmados: {leads}. No verificados (bloqueo/error): {no_verificados}. Guardado: {args.out}')
if __name__ == '__main__':
    main()
