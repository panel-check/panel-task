import argparse
import datetime
import os
import sys
import time
import traceback
import psycopg2
import requests
import guard
from runs import registrar
from core import consultar_resolucion, crear_sesion
ESTADOS_FINALES = ('Concedida', 'Denegada')
SIN_LEER_SEGUIDAS = 10
ESPERA_SIN_LEER_MINUTOS = 10
ARGENTINA = datetime.timezone(datetime.timedelta(hours=-3))

def leer_meses(texto: str) -> list:
    meses = [m.strip() for m in (texto or '').split(',') if m.strip()]
    for m in meses:
        datetime.datetime.strptime(m, '%Y-%m')
    return meses

def momento_de_corte(hora: str, ahora: datetime.datetime):
    if not hora:
        return None
    h = datetime.datetime.strptime(hora, '%H:%M').time()
    return ahora.replace(hour=h.hour, minute=h.minute, second=0, microsecond=0)

def esperar(conn, minutos):
    for _ in range(minutos):
        time.sleep(60)
        with conn.cursor() as cur:
            cur.execute('SELECT 1')
        conn.commit()

def elegir(cur, meses=(), solo='', saltear_dias=14) -> list:
    condiciones, valores = ([], [ESTADOS_FINALES])
    if solo:
        condiciones.append('m.es_lead IS TRUE' if solo == 'leads' else 'm.es_lead IS NOT TRUE')
    orden = 'm.estado_revisado_en NULLS FIRST, m.fecha_presentacion'
    if meses:
        condiciones.append("to_char(b.fecha, 'YYYY-MM') = ANY(%s)")
        valores.append(list(meses))
        condiciones.append('(m.estado_revisado_en IS NULL OR m.estado_revisado_en < now() - make_interval(days => %s))')
        valores.append(saltear_dias)
        orden = "to_char(b.fecha, 'YYYY-MM'), m.fecha_presentacion"
    extra = ''.join((f' AND {c}' for c in condiciones))
    cur.execute(f'\n        SELECT m.acta FROM marcas m LEFT JOIN boletines b ON b.numero = m.boletin\n        WHERE (m.estado_tramite IS NULL OR m.estado_tramite NOT IN %s)\n          -- (17/12/2026) las solicitudes con agente que trae el escaneo diario no se siguen\n          -- mientras no salgan en un boletín: no son leads y las sigue su apoderado\n          AND NOT (m.es_lead IS FALSE AND m.boletin IS NULL){extra}\n        ORDER BY {orden}, m.acta\n        ', valores)
    return [f[0] for f in cur.fetchall()]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=None)
    ap.add_argument('--max-minutes', type=float, default=None)
    ap.add_argument('--delay', type=float, default=1.5)
    ap.add_argument('--meses', default='')
    ap.add_argument('--solo', choices=('', 'leads', 'agentes'), default='')
    ap.add_argument('--hasta-hora', default='')
    ap.add_argument('--saltear-dias', type=int, default=14)
    args = ap.parse_args()
    meses = leer_meses(args.meses)
    corte = momento_de_corte(args.hasta_hora, datetime.datetime.now(ARGENTINA))
    dsn = os.environ.get('DATABASE_URL')
    if not dsn:
        sys.exit('Falta la variable de entorno DATABASE_URL')
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            pendientes = elegir(cur, meses, args.solo, args.saltear_dias)
        conn.commit()
        if args.limit:
            pendientes = pendientes[:args.limit]
        print(f'Marcas sin resolución firme a revisar: {len(pendientes)}')
        s = crear_sesion()
        concedidas = 0
        denegadas = 0
        sin_resolucion_aun = 0
        bloqueadas = 0
        otras = 0
        sin_leer = sin_leer_seguidas = 0
        inicio_corrida = time.time()
        for i, acta in enumerate(pendientes, 1):
            if args.max_minutes and (time.time() - inicio_corrida) / 60 >= args.max_minutes:
                print(f'Se llegó al tope de {args.max_minutes:g} minutos: el resto sigue en la próxima corrida.')
                break
            if corte and datetime.datetime.now(ARGENTINA) >= corte:
                print(f'Se llegó a la hora de corte ({args.hasta_hora}): el resto sigue en la próxima corrida.')
                break
            if sin_leer_seguidas >= SIN_LEER_SEGUIDAS and corte:
                print(f'INPI no devuelve expedientes: espero {ESPERA_SIN_LEER_MINUTOS} minutos y vuelvo a probar.', flush=True)
                esperar(conn, ESPERA_SIN_LEER_MINUTOS)
                s = crear_sesion()
                sin_leer_seguidas = 0
                if datetime.datetime.now(ARGENTINA) >= corte:
                    print(f'Se llegó a la hora de corte ({args.hasta_hora}): el resto sigue en la próxima corrida.')
                    break
            if sin_leer_seguidas >= SIN_LEER_SEGUIDAS:
                print('::error::INPI no devuelve expedientes (¿mantenimiento?): se corta, el resto sigue en la próxima.')
                break
            if guard.debe_cortar():
                print('Se corta la corrida por bloqueos seguidos de INPI: el resto sigue en la próxima.')
                break
            try:
                info = consultar_resolucion(s, acta)
            except requests.RequestException as e:
                print(f'  acta {acta}: INPI no contestó ({type(e).__name__})')
                info = {'bloqueado': False, 'leido': False}
            if info['bloqueado']:
                bloqueadas += 1
                print(f'  [{i}/{len(pendientes)}] acta {acta}: bloqueado por el WAF de INPI, se reintenta la próxima corrida')
                conn.commit()
                time.sleep(args.delay)
                continue
            if not info['leido']:
                sin_leer += 1
                sin_leer_seguidas += 1
                print(f'  [{i}/{len(pendientes)}] acta {acta}: INPI no devolvió el expediente, se reintenta otro día')
                conn.commit()
                time.sleep(args.delay * sin_leer_seguidas * 2)
                if sin_leer_seguidas % 3 == 0:
                    s = crear_sesion()
                continue
            sin_leer_seguidas = 0
            if not info['estado_tramite']:
                with conn.cursor() as cur:
                    cur.execute('UPDATE marcas SET estado_revisado_en = now() WHERE acta = %s', (acta,))
                sin_resolucion_aun += 1
                print(f'  [{i}/{len(pendientes)}] acta {acta}: todavía sin RESOLUCIÓN')
                conn.commit()
                time.sleep(args.delay)
                continue
            with conn.cursor() as cur:
                cur.execute('\n                    UPDATE marcas\n                    SET estado_tramite = %s, fecha_concesion = %s,\n                        numero_disposicion = %s, fecha_vencimiento_marca = %s,\n                        actualizado_en = now(), estado_revisado_en = now()\n                    WHERE acta = %s\n                    ', (info['estado_tramite'], info['fecha_concesion'], info['numero_disposicion'], info['fecha_vencimiento_marca'], acta))
            conn.commit()
            if info['estado_tramite'] == 'Concedida':
                concedidas += 1
            elif info['estado_tramite'] == 'Denegada':
                denegadas += 1
            else:
                otras += 1
            print(f"  [{i}/{len(pendientes)}] acta {acta}: {info['estado_tramite']} (concesión {info['fecha_concesion']}, vence {info['fecha_vencimiento_marca']})")
            time.sleep(args.delay)
        revisadas = concedidas + denegadas + otras + sin_resolucion_aun
        resumen = f'Revisadas: {revisadas} de {len(pendientes)}. Concedidas: {concedidas}. Denegadas: {denegadas}. Todavía sin resolución: {sin_resolucion_aun}. Otro estado: {otras}. Bloqueadas (se reintentan): {bloqueadas}. Sin leer (se reintentan): {sin_leer}.'
        print(f'::notice::{resumen}')
        print(f'\n{resumen}')
        registrar('revisar_estado.yml', {'revisadas': revisadas, 'concedidas': concedidas, 'denegadas': denegadas, 'sin_resolucion': sin_resolucion_aun, 'bloqueos': bloqueadas + sin_leer}, conn)
    finally:
        conn.close()
if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        linea = f'{type(e).__name__}: {e}'.replace('\n', ' ')
        print(f'::error::revisar_estado falló: {linea}')
        traceback.print_exc()
        sys.exit(1)
