import argparse
import os
import sys
import time
import traceback
import psycopg2
import guard
from runs import registrar
import psycopg2.extras
from core import consultar_resolucion, crear_sesion
ESTADOS_FINALES = ('Concedida', 'Denegada')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=None)
    ap.add_argument('--max-minutes', type=float, default=None)
    ap.add_argument('--delay', type=float, default=1.5)
    args = ap.parse_args()
    dsn = os.environ.get('DATABASE_URL')
    if not dsn:
        sys.exit('Falta la variable de entorno DATABASE_URL')
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('\n                SELECT acta, titular FROM marcas\n                WHERE (estado_tramite IS NULL OR estado_tramite NOT IN %s)\n                  -- (17/12/2026) las solicitudes con agente que trae el escaneo diario no se siguen\n                  -- mientras no salgan en un boletín: no son leads y las sigue su apoderado\n                  AND NOT (es_lead IS FALSE AND boletin IS NULL)\n                ORDER BY fecha_presentacion\n                ', (ESTADOS_FINALES,))
            pendientes = cur.fetchall()
        if args.limit:
            pendientes = pendientes[:args.limit]
        print(f'Marcas sin resolución firme a revisar: {len(pendientes)}')
        s = crear_sesion()
        concedidas = 0
        denegadas = 0
        sin_resolucion_aun = 0
        bloqueadas = 0
        inicio_corrida = time.time()
        for i, fila in enumerate(pendientes, 1):
            if args.max_minutes and (time.time() - inicio_corrida) / 60 >= args.max_minutes:
                print(f'Se llegó al tope de {args.max_minutes:g} minutos: el resto sigue en la próxima corrida.')
                break
            if guard.debe_cortar():
                print('Se corta la corrida por bloqueos seguidos de INPI: el resto sigue en la próxima.')
                break
            acta = fila['acta']
            info = consultar_resolucion(s, acta)
            if info['bloqueado']:
                bloqueadas += 1
                print(f'  [{i}/{len(pendientes)}] acta {acta}: bloqueado por el WAF de INPI, se reintenta la próxima corrida')
                conn.commit()
                time.sleep(args.delay)
                continue
            if not info['estado_tramite']:
                sin_resolucion_aun += 1
                print(f'  [{i}/{len(pendientes)}] acta {acta}: todavía sin RESOLUCIÓN')
                conn.commit()
                time.sleep(args.delay)
                continue
            with conn.cursor() as cur:
                cur.execute('\n                    UPDATE marcas\n                    SET estado_tramite = %s, fecha_concesion = %s,\n                        numero_disposicion = %s, fecha_vencimiento_marca = %s,\n                        actualizado_en = now()\n                    WHERE acta = %s\n                    ', (info['estado_tramite'], info['fecha_concesion'], info['numero_disposicion'], info['fecha_vencimiento_marca'], acta))
            conn.commit()
            if info['estado_tramite'] == 'Concedida':
                concedidas += 1
            elif info['estado_tramite'] == 'Denegada':
                denegadas += 1
            print(f"  [{i}/{len(pendientes)}] acta {acta}: {info['estado_tramite']} (concesión {info['fecha_concesion']}, vence {info['fecha_vencimiento_marca']})")
            time.sleep(args.delay)
        resumen = f'Revisadas: {len(pendientes)}. Concedidas: {concedidas}. Denegadas: {denegadas}. Todavía sin resolución: {sin_resolucion_aun}. Bloqueadas (se reintentan): {bloqueadas}.'
        print(f'::notice::{resumen}')
        print(f'\n{resumen}')
        registrar('revisar_estado.yml', {'revisadas': len(pendientes), 'concedidas': concedidas, 'denegadas': denegadas, 'sin_resolucion': sin_resolucion_aun, 'bloqueos': bloqueadas}, conn)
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
