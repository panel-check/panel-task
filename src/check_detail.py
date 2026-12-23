import datetime as _dt
import json
import re
import requests
from core import BASE, RE_CARACTER_SPAN, RE_GESTION, _agente_de_bloque, _get_con_reintentos, _parsear_fecha_grilla, buscar_fila_oposicion, parsear_resolucion
ESTADOS_QUE_SIRVEN = ('sin_notificar', 'notificada_en_plazo', 'plazo_vencido', 'oposicion_sin_detalle', 'vista_pendiente')
ESTADOS_CERRADOS = ('contestada', 'levantada', 'con_apoderado')
TERMINOS_CONTESTACION = ('CONTEST',)
TERMINOS_LEVANTAMIENTO = ('DESIST', 'LEVANT', 'RETIRA')
TERMINOS_PODER = ('PODER', 'RATIFICA')
_ANIO_MINIMO = 1990

def _fecha_valida(valor) -> str | None:
    if not valor or not isinstance(valor, str):
        return None
    iso = _parsear_fecha_grilla(valor)
    if not iso or int(iso[:4]) < _ANIO_MINIMO:
        return None
    return iso

def _json_de_js(html: str, variable: str):
    m = re.search('\\b' + re.escape(variable) + "\\s*=\\s*JSON\\.parse\\('((?:[^'\\\\]|\\\\.)*)'\\)", html, re.S)
    if not m:
        return (None, False)
    crudo = m.group(1).strip()
    if not crudo:
        return (None, False)
    try:
        datos = json.loads(crudo.replace("\\'", "'"))
    except ValueError:
        return (None, True)
    return (datos if isinstance(datos, list) else None, False)

def _normalizar_oposicion(o: dict) -> dict:
    agente = o.get('Agente')
    caracter = (o.get('Caracter') or '').strip()
    return {'presentacion': _fecha_valida(o.get('Fecha_Presentacion')), 'notificacion': _fecha_valida(o.get('Fecha_Notificacion')), 'vencimiento': _fecha_valida(o.get('Fecha_Vencimiento')), 'levantamiento': _fecha_valida(o.get('Fecha_Levantamiento')), 'numero': o.get('Numero'), 'agente_oponente': (f'{agente} ({caracter})' if agente and caracter else str(agente) if agente else caracter) or None, 'motivo_levantamiento': (o.get('Motivo_Levantamiento') or '').strip() or None}

def _normalizar_vista(v: dict) -> dict:
    return {'fecha': _fecha_valida(v.get('Fecha_Vista')), 'notificacion': _fecha_valida(v.get('Fecha_Notificacion')), 'vencimiento': _fecha_valida(v.get('Fecha_Vencimiento')), 'contestacion': _fecha_valida(v.get('Fecha_Contestacion')), 'tipo': (v.get('Tipo') or '').strip() or None}
RE_UBICACION_ACTUAL = re.compile('UBICACI(?:Ó|O|&#211;|&#xD3;|&Oacute;)N\\s+ACTUAL\\s*:?\\s*(?:<span[^>]*>)?(.*?)(?:</span>|</label>|<)', re.I | re.S)

def _ubicacion(html: str) -> str | None:
    m = RE_UBICACION_ACTUAL.search(html or '')
    if not m:
        return None
    texto = re.sub('\\s+', ' ', re.sub('<[^>]+>', ' ', m.group(1))).strip(' -:;,')
    return texto[:200] or None

def parsear_expediente(html: str) -> dict:
    opos_raw, err1 = _json_de_js(html, 'opos')
    vistas_raw, err2 = _json_de_js(html, 'vistas')
    m_gestion = RE_GESTION.search(html)
    bloque = m_gestion.group(1) if m_gestion else html
    m_car = RE_CARACTER_SPAN.search(bloque)
    caracter = re.sub('\\s+', ' ', m_car.group(1)).strip() if m_car else ''
    ag = _agente_de_bloque(bloque)
    return {'estado_tramite': parsear_resolucion(html)['estado_tramite'], 'oposiciones': [_normalizar_oposicion(o) for o in opos_raw or [] if isinstance(o, dict)], 'vistas': [_normalizar_vista(v) for v in vistas_raw or [] if isinstance(v, dict)], 'titular_caracter': caracter, 'ubicacion': _ubicacion(html), 'titular_agente': ag['agente'], 'titular_matricula': ag['matricula_agente'], 'error_lectura': err1 or err2, 'bloqueado': False}

def consultar_expediente(s, acta: str, timeout: int=30) -> dict:
    try:
        r = _get_con_reintentos(lambda: s.post(f'{BASE}/MarcasConsultas/Resultado', headers={'Referer': f'{BASE}/MarcasConsultas/Grilla'}, data={'acta': acta}, timeout=timeout))
    except requests.RequestException as e:
        print(f'  acta {acta}: INPI no contestó ({type(e).__name__}), se revisa en la próxima corrida')
        return {'bloqueado': True, 'estado_tramite': None, 'oposiciones': [], 'vistas': [], 'titular_caracter': '', 'titular_agente': '', 'titular_matricula': '', 'error_lectura': False}
    if 'Web Page Blocked' in r.text or 'Attack ID' in r.text:
        return {'bloqueado': True, 'estado_tramite': None, 'oposiciones': [], 'vistas': [], 'titular_caracter': '', 'titular_agente': '', 'titular_matricula': '', 'error_lectura': False}
    return parsear_expediente(r.text)

def titular_con_representante(exp: dict) -> bool:
    return bool((exp.get('titular_caracter') or '').strip() or (exp.get('titular_matricula') or '').strip())

def _filas_grilla_posteriores(archivos: list[dict], terminos, desde: str | None) -> list[dict]:
    filas = []
    for a in archivos or []:
        txt = f"{a.get('Indice') or ''} {a.get('Referencia') or ''}".upper()
        if not any((t in txt for t in terminos)):
            continue
        f = _fecha_valida(a.get('Fecha') or '')
        if desde and (not f or f < desde):
            continue
        filas.append(a)
    return filas

def _fmt(iso: str | None) -> str:
    return f'{iso[8:10]}/{iso[5:7]}/{iso[:4]}' if iso else '—'

def _vista_vigente(v: dict, fecha_publicacion: str | None) -> bool:
    if not fecha_publicacion:
        return True
    fechas = [f for f in (v['fecha'], v['notificacion'], v['vencimiento'], v['contestacion']) if f]
    return bool(fechas) and max(fechas) >= fecha_publicacion

def clasificar_estado_oposicion(exp: dict, archivos: list[dict], fecha_publicacion: str | None, hoy: _dt.date | None=None) -> dict:
    hoy = hoy or _dt.date.today()
    hoy_iso = hoy.isoformat()
    opos = [o for o in exp.get('oposiciones', []) if not (fecha_publicacion and o['presentacion'] and (o['presentacion'] < fecha_publicacion))]
    vistas = exp.get('vistas', [])
    fila_grilla = buscar_fila_oposicion(archivos or [], fecha_publicacion)
    texto_fila = f"{(fila_grilla or {}).get('Indice') or ''} {(fila_grilla or {}).get('Referencia') or ''}".upper()
    fila_opo_grilla = fila_grilla if fila_grilla and 'OPO' in texto_fila else None
    fila_vista_grilla = fila_grilla if fila_grilla and (not fila_opo_grilla) else None
    base = {'estado': 'sin_oposicion', 'sirve': None, 'detalle': '', 'presentacion': None, 'notificacion': None, 'vencimiento': None, 'levantamiento': None, 'agente_oponente': None, 'posible_apoderado': False, 'representacion_confirmada': False}

    def contestacion_desde(desde: str | None) -> bool:
        if not desde:
            return False
        if any((v['contestacion'] and v['contestacion'] >= desde for v in vistas)):
            return True
        return bool(_filas_grilla_posteriores(archivos, TERMINOS_CONTESTACION, desde))
    o = None
    extra = {}
    if opos or fila_opo_grilla:
        desde = min([x['presentacion'] for x in opos if x['presentacion']], default=None) or _fecha_valida((fila_opo_grilla or {}).get('Fecha') or '') or fecha_publicacion
        contestada = contestacion_desde(desde)
        levantada_grilla = bool(_filas_grilla_posteriores(archivos, TERMINOS_LEVANTAMIENTO, desde))

        def estado_de(x):
            if x['levantamiento'] or levantada_grilla:
                return 'levantada'
            if contestada:
                return 'contestada'
            if x['vencimiento']:
                return 'plazo_vencido' if x['vencimiento'] < hoy_iso else 'notificada_en_plazo'
            if x['notificacion']:
                return 'notificada_en_plazo'
            return 'sin_notificar'
        orden = ('notificada_en_plazo', 'sin_notificar', 'plazo_vencido', 'contestada', 'levantada')
        if opos:
            estado, o = sorted(((estado_de(x), x) for x in opos), key=lambda p: orden.index(p[0]))[0]
        else:
            estado = 'contestada' if contestada else 'levantada' if levantada_grilla else 'oposicion_sin_detalle'
    else:
        pendientes = [v for v in vistas if _vista_vigente(v, fecha_publicacion) and (not v['contestacion'])]
        if pendientes:
            v = max(pendientes, key=lambda x: (x['notificacion'] or '', x['fecha'] or ''))
            estado = 'vista_pendiente'
            extra = {'notificacion': v['notificacion'], 'vencimiento': v['vencimiento']}
        elif not vistas and fila_vista_grilla:
            desde = _fecha_valida(fila_vista_grilla.get('Fecha') or '') or fecha_publicacion
            if contestacion_desde(desde):
                return base
            estado = 'vista_pendiente'
        else:
            return base
    confirmada = titular_con_representante(exp)
    posible = False
    if not confirmada:
        posible = bool(_filas_grilla_posteriores(archivos, TERMINOS_PODER, (o or {}).get('presentacion') or fecha_publicacion))
    if confirmada:
        estado = 'con_apoderado'
    res = dict(base)
    res.update({'estado': estado, 'sirve': estado in ESTADOS_QUE_SIRVEN, 'presentacion': o['presentacion'] if o else None, 'notificacion': o['notificacion'] if o else extra.get('notificacion'), 'vencimiento': o['vencimiento'] if o else extra.get('vencimiento'), 'levantamiento': o['levantamiento'] if o else None, 'agente_oponente': o['agente_oponente'] if o else None, 'posible_apoderado': posible, 'representacion_confirmada': confirmada})
    res['detalle'] = _detalle_legible(res, exp, hoy_iso)
    return res

def _detalle_legible(r: dict, exp: dict, hoy_iso: str='') -> str:
    e = r['estado']
    if e == 'sin_notificar':
        t = f"Oposición presentada el {_fmt(r['presentacion'])}; INPI todavía no se la notificó al titular."
    elif e == 'notificada_en_plazo':
        t = f"Oposición notificada el {_fmt(r['notificacion'])}; el titular tiene hasta el {_fmt(r['vencimiento'])} para contestar." if r['vencimiento'] else f"Oposición notificada el {_fmt(r['notificacion'])}; sin vencimiento cargado todavía."
    elif e == 'plazo_vencido':
        t = f"Venció el plazo para contestar ({_fmt(r['vencimiento'])}) y no hay contestación: riesgo de abandono."
    elif e == 'contestada':
        t = 'El titular ya contestó la oposición/vista: se está trabajando.'
    elif e == 'levantada':
        t = f"Oposición levantada{(' el ' + _fmt(r['levantamiento']) if r['levantamiento'] else '')}."
    elif e == 'con_apoderado':
        t = f"El titular ya tiene representante ({(exp.get('titular_caracter') or 'agente').strip()}{(', matrícula ' + exp['titular_matricula'] if exp.get('titular_matricula') else '')})."
    elif e == 'vista_pendiente':
        if r['notificacion'] and r['vencimiento']:
            t = f"Vista de INPI notificada el {_fmt(r['notificacion'])}, sin contestar: el titular tiene hasta el {_fmt(r['vencimiento'])}." if r['vencimiento'] >= hoy_iso else f"Vista de INPI notificada el {_fmt(r['notificacion'])}: venció el plazo ({_fmt(r['vencimiento'])}) sin contestar."
        else:
            t = 'Vista de oficio de INPI sin contestar.'
    elif e == 'oposicion_sin_detalle':
        t = 'Oposición detectada en Grilla Digital; el expediente todavía no la lista en OPOSICIONES.'
    else:
        t = ''
    if r['posible_apoderado']:
        t += ' Ojo: aparece un poder en la Grilla Digital, pero el titular figura sin agente (puede ser del oponente).'
    if r['agente_oponente']:
        t += f" Agente del oponente: {r['agente_oponente']}."
    return t
