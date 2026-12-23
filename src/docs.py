import datetime as dt
import io
import re
import unicodedata
from core import BASE, _get_con_reintentos, _parsear_fecha_grilla
MAX_TEXTO_GUARDADO = 6000
RE_PLAZO = re.compile('(\\d{1,3})\\s*(?:\\(\\s*[a-záéíóúñ ]+\\s*\\))?\\s*d[ií]as\\s*(h[aá]biles|corridos)', re.I)
RE_ARTICULO = re.compile('\\bART\\.?\\s*(\\d+)\\s*(?:INC\\.?\\s*)?\\(?\\s*([A-Z])?\\s*\\)?\\s*(?:d\\s*e\\s*)?(?:l\\s*a\\s*|l\\s*)?Ley', re.I)
RE_LEY_22362 = re.compile('Ley\\s*(?:N[°º.]?\\s*)?22\\.?362', re.I)
RE_ARTICULO_LARGO = re.compile('\\b(?:art[ií]culos?|arts?\\.?)\\s*(\\d+)\\s*[°ºo]?\\s*,?\\s*(?:inc(?:isos?|\\.)?\\s*(\\(?[a-z]\\)(?:\\s*(?:y|,|e)\\s*\\(?[a-z]\\))*)\\s*)?(?:,?\\s*y\\s*(?:el\\s*)?(\\d+)\\s*[°º]?)?', re.I)
RE_CURSESE_VISTA = re.compile('c[uú]rsese\\s*vista', re.I)
VENTANA_ARTICULO = 110
RE_PARIS = re.compile('\\b6\\s*(bis|ter)\\b', re.I)
RE_CONVENIO = re.compile('Convenio\\s+(?:de\\s+|Uni[oó]n\\s+de\\s+)?(?:la\\s+Uni[oó]n\\s+de\\s+)?Par[ií]s', re.I)
RE_MOTIVO_NOTORIA = re.compile('a\\s*saber\\s*[\\"“«]([^\\"”»]{1,80})[\\"”»]', re.I)
RE_MOTIVO_TERMINO = re.compile('t[eé]rmino\\s*[\\"“«]([^\\"”»]{1,80})[\\"”»]', re.I)
RE_MOTIVO_EXPRESION = re.compile('expresi[oó]n\\s*[\\"“«]([^\\"”»]{1,80})[\\"”»]', re.I)
RE_CLASIFICACION = re.compile('limitando\\s*correctamente\\s*los\\s*productos|no\\s*corresponder\\s*a\\s*la\\s*clase|clasificaci[oó]n\\s*de\\s*(?:los\\s*)?productos', re.I)
RE_ANTECEDENTE = re.compile('acta_antecedente:\\s*(\\d+)\\s*[;,–—-]?\\s*(?:denom:\\s*(.*?))?\\s*(?=El\\s*signo|acta_antecedente|D[eé]se\\s*vista|C[uú]rsese|En\\s*virtud|Not[ií]f[ií]quese|Visto\\s*el|$)', re.I)
_LETRA = '([a-jA-J])'
_NORMALIZAR_INCISO = [(re.compile('\\binc(?:iso|\\.)?\\s*\\(?\\s*' + _LETRA + '(?![)a-zA-Zñáéíóú])'), 'inc. \\1)'), (re.compile('(\\d)\\s*[°º]?\\s*,?\\s*\\(?\\s*' + _LETRA + '\\s*\\)'), '\\1 inc. \\2)'), (re.compile('(\\d)[°º]?' + _LETRA + '(?![a-zA-Zñáéíóú)])'), '\\1 inc. \\2)'), (re.compile('(\\d)\\s*[°º]?\\s+([A-J])(?![a-zA-Zñáéíóú)])'), '\\1 inc. \\2)'), (re.compile('(\\d)\\s*[°º]?\\s+([a-j])(?![a-zñáéíóú])(?=\\s*(?:,|\\.|;|y\\s|e\\s|de\\b|del\\b|dela))'), '\\1 inc. \\2)')]
RE_INCISO_NORMALIZADO = re.compile('(\\d{1,2})\\s*[°º]?\\s*,?\\s*inc\\.\\s*([a-j])\\)((?:\\s*(?:y|e|,)\\s*\\(?[a-j]\\))*)', re.I)
RE_ANCLA_ARTICULO = re.compile('\\bart(?:[ií]culos?|s?\\.?)?\\s*\\d|alcanzad[oa]\\s*por', re.I)
RE_INCISO_SIGUIENTE = re.compile('(inc\\.\\s*[a-j]\\)(?:\\s*(?:,|y|e)\\s*[a-j]\\))*\\s*(?:,|y|e)\\s*)([a-j])(?![a-zñáéíóú)])', re.I)
RE_ARTICULO_SUELTO = re.compile('(?:\\bart[a-zíÍ]*\\.?|,|\\by|\\be)\\s*(\\d{1,2})(?![\\d.])(?!\\s*[°º]?\\s*,?\\s*inc\\.)', re.I)

def normalizar_incisos(tramo: str) -> str:
    for patron, reemplazo in _NORMALIZAR_INCISO:
        tramo = patron.sub(reemplazo, tramo)
    anterior = None
    while anterior != tramo:
        anterior, tramo = (tramo, RE_INCISO_SIGUIENTE.sub('\\1\\2)', tramo))
    return tramo

def _plano(texto: str) -> str:
    return re.sub('\\s+', ' ', texto or '').strip()

def _norm(s: str) -> str:
    n = unicodedata.normalize('NFD', s or '')
    return ''.join((c for c in n if unicodedata.category(c) != 'Mn')).upper().strip()

def parsear_vista(texto: str) -> dict:
    p = _plano(texto)
    articulos = []
    hallados = []
    for m in RE_ARTICULO.finditer(p):
        hallados.append((m.start(), f'Art. {m.group(1)}' + (f' inc. {m.group(2).lower()})' if m.group(2) else '')))
    for ley in RE_LEY_22362.finditer(p):
        desde = max(0, ley.start() - VENTANA_ARTICULO)
        tramo = normalizar_incisos(p[desde:ley.start()])
        ancla = RE_ANCLA_ARTICULO.search(tramo)
        if ancla:
            for m in RE_INCISO_NORMALIZADO.finditer(tramo, ancla.start()):
                for l in [m.group(2)] + re.findall('([a-j])\\)', m.group(3) or '', re.I):
                    hallados.append((desde + m.start(), f'Art. {m.group(1)} inc. {l.lower()})'))
            for m in RE_ARTICULO_SUELTO.finditer(tramo, ancla.start()):
                hallados.append((desde + m.start(1), f'Art. {m.group(1)}'))
        for m in RE_ARTICULO_LARGO.finditer(tramo):
            letras = re.findall('([a-z])\\)', m.group(2) or '', re.I)
            hallados += [(desde + m.start(), f'Art. {m.group(1)} inc. {l.lower()})') for l in letras] or [(desde + m.start(), f'Art. {m.group(1)}')]
            if m.group(3):
                hallados.append((desde + m.start(), f'Art. {m.group(3)}'))
    for _, art in sorted(hallados):
        if art not in articulos:
            articulos.append(art)
    articulos = [a for a in articulos if not any((o != a and o.startswith(a + ' ') for o in articulos))]
    es_ley = bool(articulos)
    antecedentes = []
    for m in RE_ANTECEDENTE.finditer(p):
        denom = (m.group(2) or '').strip(' ;.')
        antecedentes.append(f'{m.group(1)} ({denom})' if denom else m.group(1))
    plazos = []
    for m in RE_PLAZO.finditer(p):
        par = (int(m.group(1)), 'habiles' if m.group(2).lower().startswith('h') else 'corridos')
        if par not in plazos:
            plazos.append(par)
    compacto = re.sub('\\s+', '', p).lower()
    es_paris = bool(RE_PARIS.search(p)) and bool(RE_CONVENIO.search(p) or 'notoriamente' in compacto or 'emblema' in compacto)
    motivo = ''
    if es_paris:
        for m in RE_PARIS.finditer(p):
            art = f'Convenio de París, art. 6 {m.group(1).lower()}'
            if art not in articulos:
                articulos.append(art)
        m = RE_MOTIVO_NOTORIA.search(p) or RE_MOTIVO_TERMINO.search(p)
        motivo = m.group(1).strip(' .-_') if m else ''
    es_clasificacion = bool(RE_CLASIFICACION.search(p))
    if es_clasificacion and (not motivo):
        m = RE_MOTIVO_EXPRESION.search(p)
        motivo = m.group(1).strip(' .-_') if m else ''
    es_fondo = es_ley or ('ley22.362' in compacto and 'elsignopretendido' in compacto)
    es_logos = 'logotipo' in compacto
    es_formal = es_logos or es_clasificacion or 'vistaformal' in compacto or ('decreto242/19' in compacto)
    if es_fondo and es_logos:
        tipo = 'fondo_y_formal'
    elif es_fondo:
        tipo = 'fondo'
    elif es_paris:
        tipo = 'convenio_paris'
    elif es_clasificacion and (not es_logos):
        tipo = 'clasificacion'
    elif es_formal:
        tipo = 'formal'
    else:
        tipo = 'desconocido'
    return {'tipo': tipo, 'articulos': articulos, 'motivo': motivo, 'antecedentes': antecedentes, 'plazos': plazos, 'extensiones_automaticas': 'extensionesautom' in compacto, 'sin_plazo_escrito': not plazos and bool(RE_CURSESE_VISTA.search(p))}
MAX_LARGO_ANTECEDENTE = 80

def problemas_de_lectura(parsed: dict | None) -> list[str]:
    if not parsed:
        return ['no se pudo bajar o leer el PDF de la vista']
    problemas = []
    if parsed['tipo'] == 'desconocido':
        problemas.append('no se reconoce el tipo de vista')
    elif parsed['tipo'] in ('fondo', 'fondo_y_formal') and (not parsed['articulos']):
        problemas.append('es de fondo pero no se encontró el artículo')
    if not parsed['plazos'] and (not parsed.get('sin_plazo_escrito')):
        problemas.append('no se encontró el plazo para contestar')
    if any((len(a) > MAX_LARGO_ANTECEDENTE for a in parsed['antecedentes'])):
        problemas.append('la marca anterior parece traer texto de más')
    return problemas

def sumar_dias_habiles(inicio_iso: str, n: int, feriados=frozenset()) -> str:
    d = dt.date.fromisoformat(inicio_iso)
    while n > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5 and d.isoformat() not in feriados:
            n -= 1
    return d.isoformat()

def vencimiento_desde_texto(parsed: dict, notificacion_iso: str | None, fecha_vista_iso: str | None, feriados=frozenset()):
    base = notificacion_iso or fecha_vista_iso
    if not base or not parsed['plazos']:
        return (None, False)
    fechas = []
    for n, tipo in parsed['plazos']:
        if tipo == 'habiles':
            fechas.append(sumar_dias_habiles(base, n, feriados))
        else:
            fechas.append((dt.date.fromisoformat(base) + dt.timedelta(days=n)).isoformat())
    return (min(fechas), not notificacion_iso)

def plazo_legible(parsed: dict) -> str:
    return ' + '.join((f"{n} días {('hábiles' if t == 'habiles' else 'corridos')}" for n, t in parsed['plazos']))

def filas_de_vista(archivos: list[dict], desde_iso: str | None=None) -> list[dict]:
    filas = []
    for a in archivos or []:
        if 'VISTA' not in _norm(a.get('Indice') or ''):
            continue
        f = _parsear_fecha_grilla(a.get('Fecha') or '')
        if desde_iso and (not f or f < desde_iso):
            continue
        filas.append((f or '', a))
    return [a for _, a in sorted(filas, key=lambda x: x[0], reverse=True)]

def fila_de_cedula(archivos: list[dict], desde_iso: str | None) -> dict | None:
    for a in archivos or []:
        if 'CEDULA' in _norm(a.get('Indice') or ''):
            f = _parsear_fecha_grilla(a.get('Fecha') or '')
            if f and (not desde_iso or f >= desde_iso):
                return a
    return None

def descargar_texto_pdf(s, fila: dict, timeout: int=30) -> str:
    id_doc = fila.get('id_Documento_encriptado')
    ruta = fila.get('ruta') or ''
    if not id_doc or not ruta:
        return ''
    try:
        r = _get_con_reintentos(lambda: s.get(f'{BASE}/Home/edmsxidd', params={'id': id_doc, 'nombre': ruta.rsplit('/', 1)[-1]}, headers={'Referer': f'{BASE}/Home/GrillaDigital'}, timeout=timeout))
        if r.headers.get('Content-Type', '').lower() != 'application/pdf':
            return ''
        import pdfplumber
        with pdfplumber.open(io.BytesIO(r.content)) as pdf:
            return '\n'.join((p.extract_text() or '' for p in pdf.pages))
    except Exception:
        return ''

def leer_vista(s, archivos: list[dict], desde_iso: str | None, notificacion_iso: str | None=None, feriados=frozenset()) -> dict:
    filas = filas_de_vista(archivos, desde_iso)
    if not filas:
        return {}
    fila = filas[0]
    fecha_vista = _parsear_fecha_grilla(fila.get('Fecha') or '')
    texto = descargar_texto_pdf(s, fila)
    parsed = parsear_vista(texto) if texto.strip() else None
    if parsed is None or not parsed['plazos']:
        cedula = fila_de_cedula(archivos, fecha_vista)
        if cedula:
            texto_c = descargar_texto_pdf(s, cedula)
            if texto_c.strip():
                texto = (texto + '\n' + texto_c).strip()
                parsed = parsear_vista(texto)
    if not texto.strip() or parsed is None:
        return {}
    venc, estimado = vencimiento_desde_texto(parsed, notificacion_iso, fecha_vista, feriados)
    parsed.update({'texto': _plano(texto)[:MAX_TEXTO_GUARDADO], 'fecha_vista': fecha_vista, 'vencimiento_texto': venc, 'vencimiento_estimado': estimado})
    return parsed
