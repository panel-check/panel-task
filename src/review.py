import argparse
import datetime
import os
import re
import statistics
import sys
import time
import unicodedata
import psycopg2
import psycopg2.extras
import notices
import guard
from same import marcar_por_misma_marca
from days import ahora_argentina, hoy_argentina
from check_detail import clasificar_estado_oposicion, consultar_expediente
from core import _parsear_fecha_grilla, buscar_archivos_grilla, crear_sesion
from docs import filas_de_vista, leer_vista, plazo_legible, problemas_de_lectura

def _norm(texto: str) -> str:
    s = unicodedata.normalize('NFD', texto or '')
    return ''.join((c for c in s if unicodedata.category(c) != 'Mn')).upper().strip()

def _fechas(archivos, contiene):
    out = []
    for a in archivos:
        if contiene in _norm(a.get('Indice') or ''):
            f = _parsear_fecha_grilla(a.get('Fecha') or '')
            if f:
                out.append(f)
    return sorted(out)

def _fechas_contestacion(archivos):
    out = []
    for a in archivos:
        indice, referencia = (_norm(a.get('Indice') or ''), _norm(a.get('Referencia') or ''))
        if 'CONTEST' in indice or 'CONTEST' in referencia or 'RESPUESTA VISTA' in referencia or ('RESPUESTA A VISTA' in referencia):
            f = _parsear_fecha_grilla(a.get('Fecha') or '')
            if f:
                out.append(f)
    return sorted(out)

def clasificar(archivos):
    ingreso = next(iter(_fechas([a for a in archivos if 'SOLICITUD DE MARCA' in _norm(a.get('Referencia') or '')], 'RECIBO DE INGRESO')), None)
    if _fechas(archivos, 'HOJA PUBLICACION'):
        return ('publicada', ingreso, None)
    vistas = _fechas(archivos, 'VISTA')
    ordenes = _fechas(archivos, 'ORDEN DE PUBLICACION')
    contestaciones = _fechas_contestacion(archivos)
    if vistas:
        ultima = vistas[-1]
        if any((o >= ultima for o in ordenes)):
            return ('orden_publicacion', ingreso, ultima)
        resuelta = any((c >= ultima for c in contestaciones))
        return ('vista_resuelta' if resuelta else 'vista_pendiente', ingreso, ultima)
    if ordenes:
        return ('orden_publicacion', ingreso, None)
    return ('en_examen', ingreso, None)
ESTADOS_VISTA_QUE_SIRVEN = ('sin_notificar', 'notificada_en_plazo', 'plazo_vencido')
ESTADOS_VISTA_CERRADOS = ('resuelta', 'con_apoderado', 'denegada')
GRILLA_CERRADA = ('publicada', 'vista_con_apoderado', 'vista_denegada')
TZ_AR = 'America/Argentina/Buenos_Aires'
_SQL_ABIERTA = f"\n      es_lead = true AND boletin IS NULL\n      AND COALESCE(vista_grilla_estado, '') NOT IN {GRILLA_CERRADA}\n      AND COALESCE(vista_estado, '') NOT IN {ESTADOS_VISTA_CERRADOS}\n      AND COALESCE(estado_tramite, '') <> 'Denegada'\n      -- pasó el vencimiento de la vista hace más de N días: ya no hay nada que ofrecer\n      AND NOT COALESCE(tuvo_vista IS TRUE AND vista_sirve IS TRUE\n               AND LEAST(vista_vencimiento_calculado, vista_fecha_vencimiento) < %(hoy)s::date - %(dias_venc)s, false)\n"
_SQL_REVISADA_EL = f"(vista_revisada_en AT TIME ZONE '{TZ_AR}')::date"
_SQL_COLUMNAS = "acta, COALESCE(NULLIF(denominacion, ''), denominacion_inpi) AS denominacion, titular,\n       fecha_presentacion::date AS presentada, vista_grilla_estado AS estado_previo"

def sql_candidatas(repaso: bool) -> str:
    if repaso:
        return f'\n            SELECT {_SQL_COLUMNAS}\n            FROM marcas\n            WHERE tuvo_vista IS TRUE AND {_SQL_ABIERTA}\n              AND (vista_revisada_en IS NULL OR {_SQL_REVISADA_EL} < %(hoy)s::date)\n            ORDER BY vista_revisada_en ASC NULLS FIRST, fecha_presentacion ASC\n        '
    return f"\n        SELECT {_SQL_COLUMNAS}\n        FROM marcas\n        WHERE {_SQL_ABIERTA}\n          AND contactado IS NOT TRUE\n          AND no_contactar_en IS NULL  -- «No contactar» del panel (12/11/2026)\n          AND fecha_presentacion IS NOT NULL\n          AND fecha_presentacion::date <= %(hoy)s::date - %(dias_min)s\n          AND (%(edad_max)s::int IS NULL OR fecha_presentacion::date >= %(hoy)s::date - %(edad_max)s::int)\n          AND (vista_revisada_en IS NULL\n               OR {_SQL_REVISADA_EL} <= %(hoy)s::date - CASE\n                    WHEN tuvo_vista IS TRUE AND vista_sirve IS TRUE THEN %(cada_vista)s\n                    -- con orden de publicación y todavía sin boletín: como las viejas (16/11/2026)\n                    WHEN vista_grilla_estado = 'orden_publicacion' THEN %(cada)s\n                    WHEN %(hoy)s::date - fecha_presentacion::date < %(dias_jovenes)s THEN %(cada_joven)s\n                    ELSE %(cada)s END)\n        ORDER BY (tuvo_vista IS TRUE AND vista_sirve IS TRUE) DESC, vista_revisada_en ASC NULLS FIRST, fecha_presentacion ASC\n    "
DIAS_PREVIOS = (7, 1, 2)

def cadencias(hoy: datetime.date, previos=DIAS_PREVIOS, joven=1, joven_previo=1, vieja=2, vieja_previo=2, forzar=None) -> dict:
    if forzar:
        return {'cada_joven': forzar, 'cada': forzar}
    if hoy.isoweekday() in previos:
        return {'cada_joven': joven_previo, 'cada': vieja_previo}
    return {'cada_joven': joven, 'cada': vieja}

def momento_de_corte(ahora: datetime.datetime, hora: datetime.time):
    corte = ahora.replace(hour=hora.hour, minute=hora.minute, second=0, microsecond=0)
    if corte > ahora:
        return corte
    if ahora - corte < datetime.timedelta(hours=12):
        return None
    return corte + datetime.timedelta(days=1)

def resumen_notificadas(conn, hoy_iso: str) -> tuple[int, int]:
    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) FILTER (WHERE vista_detectada_en\n                         < (vista_fecha_notificacion + time '06:00') AT TIME ZONE '{TZ_AR}'),\n                       COUNT(*)\n                FROM marcas WHERE tuvo_vista IS TRUE AND vista_fecha_notificacion = %s::date", (hoy_iso,))
        antes, total = cur.fetchone()
    return (int(antes or 0), int(total or 0))

def en_estudio_de_fondo(ubicacion: str | None) -> bool:
    t = _norm(re.sub('[^A-Za-zÁÉÍÓÚáéíóúÑñ]+', ' ', ubicacion or ''))
    return 'ESTUDIO' in t.split() and 'FONDO' in t.split()

def vistas_abiertas_expediente(exp: dict) -> list[str]:
    return sorted((v['fecha'] for v in (exp or {}).get('vistas', []) if v.get('fecha') and (not v.get('contestacion'))))

def necesita_grilla(exp: dict | None, estado_previo: str | None=None) -> bool:
    if not exp or exp.get('bloqueado') or exp.get('error_lectura'):
        return True
    if exp.get('vistas') or exp.get('estado_tramite'):
        return True
    if estado_previo == 'orden_publicacion':
        return False
    return not en_estudio_de_fondo(exp.get('ubicacion'))

def cerrar_denegadas_conocidas(conn):
    with conn.cursor() as cur:
        cur.execute("UPDATE marcas SET vista_estado = 'denegada', vista_sirve = false,\n                      vista_detalle = 'INPI denegó la solicitud: la vista ya no se revisa.'\n               WHERE tuvo_vista IS TRUE AND boletin IS NULL AND estado_tramite = 'Denegada'\n                 AND vista_estado IS DISTINCT FROM 'denegada'")
        n = cur.rowcount
    conn.commit()
    if n:
        print(f'Vistas cerradas porque la marca ya figuraba denegada: {n}', flush=True)
    return n

def _denegada(exp) -> bool:
    return (exp.get('estado_tramite') or '').strip().lower().startswith('deneg')

def _estado_vista(est, hoy_iso, venc_texto=None):
    e = est['estado']
    if e == 'con_apoderado':
        return 'con_apoderado'
    if e == 'vista_pendiente':
        venc = min((v for v in (est['vencimiento'], venc_texto) if v), default=None)
        if venc:
            return 'plazo_vencido' if venc < hoy_iso else 'notificada_en_plazo'
        return 'notificada_en_plazo' if est['notificacion'] else 'sin_notificar'
    if e == 'sin_oposicion':
        return 'resuelta'
    return None
TIPOS_LEGIBLES = {'fondo': 'de fondo', 'formal': 'formal (logotipos)', 'fondo_y_formal': 'de fondo y formal', 'convenio_paris': 'por el Convenio de París', 'clasificacion': 'formal (productos y servicios)'}

def _fmt(iso):
    return f'{iso[8:10]}/{iso[5:7]}/{iso[:4]}' if iso else '—'

def _detalle_vista(est, pdf):
    partes = [f"Vista {TIPOS_LEGIBLES.get(pdf.get('tipo'), 'de INPI')}"]
    if pdf.get('articulos'):
        partes[0] += ': ' + ', '.join((a + (' de la Ley 22.362' if a.startswith('Art.') else '') for a in pdf['articulos']))
    if pdf.get('motivo'):
        partes.append(f"motivo: «{pdf['motivo']}»")
    if pdf.get('antecedentes'):
        partes.append('parecida a ' + '; '.join(pdf['antecedentes']))
    if est.get('notificacion'):
        partes.append(f"notificada el {_fmt(est['notificacion'])}")
    if pdf.get('vencimiento_texto'):
        marca = ' (estimado, todavía sin notificación)' if pdf.get('vencimiento_estimado') else ''
        partes.append(f"plazo según el texto: {plazo_legible(pdf)}, hasta el {_fmt(pdf['vencimiento_texto'])}{marca}")
    elif pdf.get('sin_plazo_escrito'):
        partes.append('la vista no escribe el plazo')
    if est.get('vencimiento'):
        partes.append(f"INPI marca el {_fmt(est['vencimiento'])}")
    return ' · '.join(partes)

def _texto_guardado(conn, acta):
    with conn.cursor() as cur:
        cur.execute('SELECT vista_texto FROM marcas WHERE acta = %s', (acta,))
        r = cur.fetchone()
    return (r[0] if r else None) or ''

def enviar_aviso_vistas(items):
    if items:
        notices.dejar('vista_sin_entender', {'items': items})

def reinterpretar(conn, hoy_iso, avisar=True):
    from days import cargar_feriados
    from docs import parsear_vista, vencimiento_desde_texto
    feriados = cargar_feriados(conn)
    iso = lambda d: d.isoformat() if d else None
    cambiadas = 0
    sin_entender = []
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT acta, denominacion, vista_texto, vista_fecha, vista_fecha_notificacion, vista_fecha_vencimiento,\n                      vista_estado, vista_tipo, vista_articulos, vista_motivo, vista_vencimiento_calculado\n               FROM marcas WHERE tuvo_vista IS TRUE AND COALESCE(vista_texto, '') <> '' ORDER BY acta")
        filas = cur.fetchall()
    print(f'Vistas guardadas con texto: {len(filas)}', flush=True)
    for f in filas:
        pdf = parsear_vista(f['vista_texto'])
        venc, estimado = vencimiento_desde_texto(pdf, iso(f['vista_fecha_notificacion']), iso(f['vista_fecha']), feriados)
        pdf.update({'vencimiento_texto': venc, 'vencimiento_estimado': estimado})
        est = {'notificacion': iso(f['vista_fecha_notificacion']), 'vencimiento': iso(f['vista_fecha_vencimiento'])}
        estado = f['vista_estado']
        if estado in ('sin_notificar', 'notificada_en_plazo', 'plazo_vencido'):
            estado = _estado_vista({'estado': 'vista_pendiente', **est}, hoy_iso, venc)
        nuevo = (pdf['tipo'], ', '.join(pdf['articulos']) or None, pdf['motivo'] or None)
        anterior = (f['vista_tipo'], f['vista_articulos'], f['vista_motivo'])
        with conn.cursor() as cur:
            cur.execute('UPDATE marcas SET vista_tipo = %s, vista_articulos = %s, vista_motivo = %s, vista_plazo = %s,\n                          vista_antecedente = COALESCE(%s, vista_antecedente),\n                          vista_vencimiento_calculado = %s, vista_estado = %s,\n                          vista_sirve = %s, vista_detalle = %s\n                   WHERE acta = %s', (pdf['tipo'], ', '.join(pdf['articulos']) or None, pdf['motivo'] or None, plazo_legible(pdf) or None, '; '.join(pdf['antecedentes']) or None, venc, estado, estado in ESTADOS_VISTA_QUE_SIRVEN, _detalle_vista(est, pdf), f['acta']))
        conn.commit()
        problemas = problemas_de_lectura(pdf) if estado != 'resuelta' else []
        if problemas:
            print(f"    sin entender ({'; '.join(problemas)}): texto de {len(f['vista_texto'] or '')} caracteres (va en el mail de aviso)", flush=True)
            sin_entender.append({'acta': f['acta'], 'marca': f['denominacion'], 'tipo': pdf['tipo'], 'problemas': problemas, 'texto': f['vista_texto']})
        if nuevo != anterior:
            cambiadas += 1
        print(f"  acta {f['acta']}: {pdf['tipo']} · {', '.join(pdf['articulos']) or 'sin artículo'}{(' · motivo ' + pdf['motivo'] if pdf['motivo'] else '')} · {plazo_legible(pdf) or 'sin plazo'} · vence {venc or '—'}{('  (antes: ' + str(anterior[0]) + ')' if nuevo != anterior else '')}", flush=True)
    print(f'Reinterpretadas: {len(filas)}; con tipo, artículo o motivo distinto: {cambiadas}; sin entender: {len(sin_entender)}', flush=True)
    if avisar:
        enviar_aviso_vistas(sin_entender)

def guardar_resultado(conn, acta, categoria, datos_vista):
    with conn.cursor() as cur:
        if datos_vista and datos_vista['estado'] == 'denegada':
            cur.execute("UPDATE marcas SET vista_grilla_estado = %s, vista_revisada_en = now(), tuvo_vista = true,\n                          vista_estado = 'denegada', vista_sirve = false, vista_detalle = %s\n                   WHERE acta = %s", (categoria, datos_vista['detalle'], acta))
        elif datos_vista:
            cur.execute('\n                UPDATE marcas SET\n                    vista_grilla_estado = %s, vista_revisada_en = now(),\n                    tuvo_vista = true,\n                    vista_estado = %s, vista_sirve = %s, vista_detalle = %s,\n                    vista_fecha = %s, vista_fecha_notificacion = %s, vista_fecha_vencimiento = %s,\n                    vista_detectada_en = COALESCE(vista_detectada_en, now()),\n                    -- lo que sale del PDF: si esta vez no se pudo leer, queda lo que ya había\n                    vista_tipo = COALESCE(%s, vista_tipo), vista_articulos = COALESCE(%s, vista_articulos),\n                    vista_motivo = %s,\n                    vista_antecedente = COALESCE(%s, vista_antecedente), vista_plazo = COALESCE(%s, vista_plazo),\n                    vista_vencimiento_calculado = COALESCE(%s, vista_vencimiento_calculado),\n                    vista_texto = COALESCE(%s, vista_texto),\n                    vista_pdf_leido_en = CASE WHEN %s THEN now() ELSE vista_pdf_leido_en END\n                WHERE acta = %s\n                ', (categoria, datos_vista['estado'], datos_vista['estado'] in ESTADOS_VISTA_QUE_SIRVEN, datos_vista['detalle'], datos_vista['fecha'], datos_vista['notificacion'], datos_vista['vencimiento'], datos_vista.get('tipo'), datos_vista.get('articulos'), datos_vista.get('motivo') or None, datos_vista.get('antecedente'), datos_vista.get('plazo'), datos_vista.get('vencimiento_calculado'), datos_vista.get('texto'), bool(datos_vista.get('tipo')), acta))
        else:
            cur.execute('UPDATE marcas SET vista_grilla_estado = %s, vista_revisada_en = now() WHERE acta = %s', (categoria, acta))
            if categoria in ('publicada', 'orden_publicacion'):
                cur.execute("UPDATE marcas SET vista_estado = 'resuelta', vista_sirve = false WHERE acta = %s AND tuvo_vista IS TRUE AND vista_estado IS DISTINCT FROM 'resuelta'", (acta,))
    conn.commit()

def _percentil(valores, p):
    v = sorted(valores)
    return v[min(len(v) - 1, int(round(p * (len(v) - 1))))]

def main():
    ap = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--dias-minimos', type=int, default=3)
    ap.add_argument('--limite', type=int, default=600)
    ap.add_argument('--delay', type=float, default=1.5)
    ap.add_argument('--max-minutes', type=float, default=90)
    ap.add_argument('--guardar', action='store_true')
    ap.add_argument('--dias-entre-revisiones', type=int, default=2)
    ap.add_argument('--dias-entre-revisiones-jovenes', type=int, default=1)
    ap.add_argument('--dias-entre-revisiones-jovenes-previo', type=int, default=1)
    ap.add_argument('--dias-entre-revisiones-previo', type=int, default=2)
    ap.add_argument('--dias-previos', default='7,1,2')
    ap.add_argument('--forzar-cada', type=int, default=0)
    ap.add_argument('--edad-maxima', type=int, default=0)
    ap.add_argument('--dias-jovenes', type=int, default=30)
    ap.add_argument('--dias-entre-revisiones-vista', type=int, default=1)
    ap.add_argument('--dias-despues-vencimiento', type=int, default=7)
    ap.add_argument('--hasta-hora', default='')
    ap.add_argument('--hoy', default='')
    ap.add_argument('--solo-grilla', action='store_true')
    ap.add_argument('--repaso', action='store_true')
    ap.add_argument('--reinterpretar', action='store_true')
    ap.add_argument('--actas', default='')
    args = ap.parse_args()
    actas_pedidas = [a.strip() for a in args.actas.split(',') if a.strip()]
    database_url = os.environ.get('DATABASE_URL') or os.environ.get('DATABASE_PUBLIC_URL')
    if not database_url:
        print('Falta DATABASE_URL (o DATABASE_PUBLIC_URL)', file=sys.stderr)
        sys.exit(1)
    conn = psycopg2.connect(database_url)
    if args.reinterpretar:
        reinterpretar(conn, hoy_argentina())
        conn.close()
        return
    hasta = None
    if args.hasta_hora:
        hasta = momento_de_corte(ahora_argentina(), datetime.datetime.strptime(args.hasta_hora, '%H:%M').time())
        if hasta is None:
            print(f'Ya pasó la hora de corte ({args.hasta_hora} de Argentina): no se revisa nada hoy, queda para mañana.', flush=True)
            conn.close()
            return
    from days import cargar_feriados
    feriados = cargar_feriados(conn)
    print(f'Feriados cargados para contar días hábiles: {len(feriados)}', flush=True)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM information_schema.columns WHERE table_name = 'marcas' AND column_name = 'vista_motivo'")
        if not cur.fetchone()[0]:
            sys.exit('Faltan las columnas de vista en la tabla marcas: se crean solas cuando el panel arranca con el último deploy. Reintentar en unos minutos.')
    hoy_iso = args.hoy or hoy_argentina()
    if args.guardar:
        cerrar_denegadas_conocidas(conn)
        marcar_por_misma_marca(conn)
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        if actas_pedidas:
            cur.execute("\n                SELECT acta, COALESCE(NULLIF(denominacion, ''), denominacion_inpi) AS denominacion, titular,\n                       COALESCE(fecha_presentacion::date, CURRENT_DATE) AS presentada\n                FROM marcas WHERE acta = ANY(%s)\n                ", (actas_pedidas,))
            todas = sorted(cur.fetchall(), key=lambda r: actas_pedidas.index(r['acta']))
            faltan = set(actas_pedidas) - {r['acta'] for r in todas}
            if faltan:
                print(f"AVISO: estas actas no están en la base: {', '.join(sorted(faltan))}", flush=True)
        else:
            cad = cadencias(datetime.date.fromisoformat(hoy_iso), previos=tuple((int(d) for d in args.dias_previos.split(',') if d.strip())), joven=args.dias_entre_revisiones_jovenes, joven_previo=args.dias_entre_revisiones_jovenes_previo, vieja=args.dias_entre_revisiones, vieja_previo=args.dias_entre_revisiones_previo, forzar=args.forzar_cada or None)
            if not args.repaso:
                print(f"Cadencia de hoy (marcas sin vista): jóvenes cada {cad['cada_joven']} día(s), más viejas cada {cad['cada']}" + (f'; solo presentadas hace {args.edad_maxima} días o menos' if args.edad_maxima else ''), flush=True)
            cur.execute(sql_candidatas(args.repaso), {'hoy': hoy_iso, 'dias_min': args.dias_minimos, 'dias_venc': args.dias_despues_vencimiento, 'cada_vista': args.dias_entre_revisiones_vista, 'dias_jovenes': args.dias_jovenes, 'edad_max': args.edad_maxima or None, **cad})
            todas = cur.fetchall()
    if not args.guardar:
        conn.close()
    marcas = todas[:args.limite]
    if args.repaso:
        print(f'Repaso de vistas: {len(todas)} marcas con una vista abierta. A consultar en esta corrida: {len(marcas)}.', flush=True)
    else:
        print(f'Leads pre-boletín con {args.dias_minimos}+ días: {len(todas)}. A consultar en esta prueba: {len(marcas)}.', flush=True)
    s = crear_sesion()
    inicio = time.time()
    duraciones, duraciones_exp, duraciones_pdf = ([], [], [])
    conteo, candidatas = ({}, [])
    sin_entender = []
    consultadas = 0
    corte = None
    for n, m in enumerate(marcas, 1):
        if (time.time() - inicio) / 60 >= args.max_minutes:
            corte = 'se agotó el tiempo de la prueba'
            break
        if hasta and ahora_argentina() >= hasta:
            corte = f'se llegó a la hora de corte ({args.hasta_hora})'
            break
        if guard.debe_cortar():
            corte = 'INPI bloqueó consultas seguidas'
            break
        t0 = time.time()
        exp_previo, abiertas = (None, [])
        if not args.solo_grilla:
            try:
                exp_previo = consultar_expediente(s, m['acta'])
            except Exception as e:
                print(f"  [{n}/{len(marcas)}] acta {m['acta']}: expediente con error {e}", flush=True)
            abiertas = vistas_abiertas_expediente(exp_previo) if exp_previo and (not exp_previo.get('bloqueado')) else []
        if args.solo_grilla or necesita_grilla(exp_previo, m.get('estado_previo')):
            if exp_previo is not None:
                time.sleep(args.delay)
            try:
                archivos = buscar_archivos_grilla(s, m['acta'])
            except Exception as e:
                print(f"  [{n}/{len(marcas)}] acta {m['acta']}: error {e}", flush=True)
                archivos = []
            if not archivos:
                categoria, ingreso, vista = ('sin_datos', None, None)
            else:
                categoria, ingreso, vista = clasificar(archivos)
        else:
            archivos = []
            categoria = 'orden_publicacion' if m.get('estado_previo') == 'orden_publicacion' else 'en_examen'
            ingreso, vista = (str(m['presentada']) if m.get('presentada') else None, None)
            conteo['sin_grilla'] = conteo.get('sin_grilla', 0) + 1
        if abiertas and categoria in ('en_examen', 'sin_datos', 'orden_publicacion') and (not any((o >= abiertas[-1] for o in _fechas(archivos, 'ORDEN DE PUBLICACION')))):
            categoria, vista = ('vista_pendiente', abiertas[-1])
            conteo['vista_solo_expediente'] = conteo.get('vista_solo_expediente', 0) + 1
        dt_grilla = time.time() - t0
        duraciones.append(dt_grilla)
        consultadas += 1
        extra = ''
        datos_vista = None
        guardable = categoria != 'sin_datos'
        leer_pdf = categoria == 'vista_pendiente' or (actas_pedidas and categoria == 'vista_resuelta')
        if leer_pdf:
            t1 = time.time()
            try:
                if exp_previo is not None and (not exp_previo.get('bloqueado')):
                    exp = exp_previo
                else:
                    exp = consultar_expediente(s, m['acta'])
                if exp.get('bloqueado'):
                    categoria, guardable = ('vista_sin_expediente', False)
                    extra = ' | expediente: bloqueado por el WAF, se reintenta'
                elif _denegada(exp):
                    categoria = 'vista_denegada'
                    datos_vista = {'estado': 'denegada', 'fecha': vista, 'notificacion': None, 'vencimiento': None, 'detalle': 'INPI denegó la solicitud: la vista ya no se revisa.'}
                    extra = ' | expediente: DENEGADA'
                else:
                    est = clasificar_estado_oposicion(exp, archivos, None)
                    duraciones_exp.append(time.time() - t1)
                    time.sleep(args.delay)
                    pdf = {}
                    sin_pdf_aun = not filas_de_vista(archivos, ingreso)
                    if sin_pdf_aun:
                        extra += ' | PDF: todavía no está en la Grilla (se lee cuando INPI la notifique)'
                    elif est['estado'] in ('vista_pendiente', 'con_apoderado') or actas_pedidas:
                        t2 = time.time()
                        try:
                            pdf = leer_vista(s, archivos, ingreso, est['notificacion'], feriados)
                        except Exception as e:
                            extra += f' | pdf: error {e}'
                        duraciones_pdf.append(time.time() - t2)
                        time.sleep(args.delay)
                    estado_v = _estado_vista(est, hoy_iso, pdf.get('vencimiento_texto'))
                    if estado_v is None:
                        categoria, guardable = ('vista_sin_expediente', False)
                    else:
                        extra = f" | expediente: {estado_v}, notif {est['notificacion'] or '—'}, vence {est['vencimiento'] or '—'}" + extra
                        if pdf:
                            extra += f" | PDF: {pdf['tipo']}, {', '.join(pdf['articulos']) or 'sin artículo'}{(', parecida a ' + '; '.join(pdf['antecedentes']) if pdf['antecedentes'] else '')}, plazo {plazo_legible(pdf) or 'no encontrado'}, vence según texto {pdf.get('vencimiento_texto') or '—'}"
                        elif est['estado'] in ('vista_pendiente', 'con_apoderado') and (not sin_pdf_aun):
                            extra += ' | PDF: no se pudo leer'
                        if (est['estado'] in ('vista_pendiente', 'con_apoderado') or actas_pedidas) and (not sin_pdf_aun):
                            problemas = problemas_de_lectura(pdf or None)
                            if problemas and args.guardar and pdf.get('texto') and (_texto_guardado(conn, m['acta']) == pdf['texto']):
                                problemas = []
                            if problemas:
                                sin_entender.append({'acta': m['acta'], 'marca': m['denominacion'], 'tipo': pdf.get('tipo'), 'problemas': problemas, 'texto': pdf.get('texto')})
                                extra += ' | LECTOR: ' + '; '.join(problemas)
                        datos_vista = {'estado': estado_v, 'fecha': vista, 'notificacion': est['notificacion'], 'vencimiento': est['vencimiento'], 'detalle': _detalle_vista(est, pdf) if pdf else est['detalle'], 'tipo': pdf.get('tipo'), 'articulos': ', '.join(pdf['articulos']) if pdf.get('articulos') else None, 'motivo': pdf.get('motivo') or None, 'antecedente': '; '.join(pdf['antecedentes']) if pdf.get('antecedentes') else None, 'plazo': plazo_legible(pdf) if pdf.get('plazos') else None, 'vencimiento_calculado': pdf.get('vencimiento_texto'), 'texto': pdf.get('texto')}
                        if estado_v == 'con_apoderado':
                            categoria = 'vista_con_apoderado'
                        elif estado_v == 'resuelta':
                            categoria = 'vista_resuelta'
                        if actas_pedidas and pdf.get('texto'):
                            print(f"      texto de la vista leído: {len(pdf['texto'])} caracteres", flush=True)
            except Exception as e:
                categoria, guardable = ('vista_sin_expediente', False)
                extra = f' | expediente: error {e}'
            if categoria == 'vista_pendiente':
                candidatas.append((m, ingreso, vista, extra))
        elif categoria == 'vista_resuelta':
            datos_vista = {'estado': 'resuelta', 'fecha': vista, 'notificacion': None, 'vencimiento': None, 'detalle': 'La vista ya se resolvió: hay una Orden de Publicación o una contestación posterior.'}
        if args.guardar and guardable:
            try:
                guardar_resultado(conn, m['acta'], categoria, datos_vista)
            except Exception as e:
                conn.rollback()
                extra += f' | NO se pudo guardar: {e}'
        conteo[categoria] = conteo.get(categoria, 0) + 1
        dias = (datetime.date.fromisoformat(hoy_iso) - m['presentada']).days
        print(f"  [{n}/{len(marcas)}] acta {m['acta']} ({dias} d): {categoria} [{dt_grilla:.1f} s]{extra}", flush=True)
        time.sleep(args.delay)
    total_s = time.time() - inicio
    lineas = [f'Repaso de vistas: {len(todas)} marcas con una vista abierta (consultadas: {consultadas})' if args.repaso else f'Leads pre-boletín con {args.dias_minimos}+ días: {len(todas)} (consultadas: {consultadas})', f'Tiempo total de la prueba: {total_s / 60:.1f} min ({total_s / max(consultadas, 1):.1f} s por marca, incluida la espera de {args.delay} s)']
    if duraciones:
        lineas += [f'Grilla (2 consultas a INPI): promedio {statistics.mean(duraciones):.1f} s, mediana {statistics.median(duraciones):.1f} s, p95 {_percentil(duraciones, 0.95):.1f} s, máximo {max(duraciones):.1f} s', f'Proyección de 600 marcas por noche: ≈ {600 * total_s / max(consultadas, 1) / 60:.0f} min']
    if duraciones_exp:
        lineas.append(f'Expediente (solo marcas con vista): {len(duraciones_exp)} consultas, promedio {statistics.mean(duraciones_exp):.1f} s')
    if duraciones_pdf:
        lineas.append(f'PDF de la vista (descarga + lectura): {len(duraciones_pdf)} consultas, promedio {statistics.mean(duraciones_pdf):.1f} s')
    lineas.append(f"Consultas OK / bloqueadas por el WAF: {guard._estado['ok']} / {guard._estado['bloqueadas']}")
    if corte:
        lineas.append(f'AVISO: la prueba se cortó antes de terminar: {corte}')
    if args.guardar and args.repaso:
        antes, total = resumen_notificadas(conn, hoy_iso)
        if total:
            lineas.append(f'Vistas notificadas hoy: {total}; encontradas antes de la notificación: {antes} ({100 * antes // total} %)')
    if args.guardar:
        enviar_aviso_vistas(sin_entender)
        marcar_por_misma_marca(conn)
        conn.close()
        lineas.append('Resultado guardado en el panel (columnas de vista de cada marca)')
    print('\n=== Resultado de la prueba ===')
    print('\n'.join(lineas))
    print('\nPor categoría:')
    for k, v in sorted(conteo.items(), key=lambda kv: -kv[1]):
        print(f'  {k}: {v}')
    print(f'\nCandidatas con vista pendiente: {len(candidatas)}')
    for m, ingreso, vista, extra in candidatas:
        print(f"  acta {m['acta']} · ingreso {ingreso or '—'} · vista {vista or '—'}{extra}")
    resumen_gh = os.environ.get('GITHUB_STEP_SUMMARY')
    if resumen_gh:
        with open(resumen_gh, 'a', encoding='utf-8') as f:
            f.write('## Prueba de vistas en pre-boletín (solo lectura)\n\n')
            f.write('\n'.join((f'- {l}' for l in lineas)) + '\n\n')
            f.write('| Categoría | Marcas |\n|---|---|\n')
            for k, v in sorted(conteo.items(), key=lambda kv: -kv[1]):
                f.write(f'| {k} | {v} |\n')
            if candidatas:
                f.write('\n### Candidatas con vista pendiente\n\n| Acta | Ingreso | Vista | Expediente |\n|---|---|---|---|\n')
                for m, ingreso, vista, extra in candidatas:
                    f.write(f"| {m['acta']} | {ingreso or '—'} | {vista or '—'} | {extra.replace(' | expediente: ', '')} |\n")
if __name__ == '__main__':
    main()
