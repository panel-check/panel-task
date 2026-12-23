import argparse
import os
import sys
import time
import traceback
import psycopg2
import psycopg2.extras
import guard
from runs import registrar
from core import BASE, RE_CUIT_SPAN, _get_con_reintentos, crear_sesion, datos_generales_de_pagina, denominacion_por_webservice

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=None)
    ap.add_argument('--max-minutes', type=float, default=None)
    ap.add_argument('--delay', type=float, default=1.5)
    ap.add_argument('--incluir-no-leads', action='store_true')
    args = ap.parse_args()
    dsn = os.environ.get('DATABASE_URL') or os.environ.get('DATABASE_PUBLIC_URL')
    if not dsn:
        sys.exit('Falta DATABASE_URL (o DATABASE_PUBLIC_URL)')
    conn = psycopg2.connect(dsn)
    filtro_lead = '' if args.incluir_no_leads else 'AND es_lead IS NOT FALSE'
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(f"\n            SELECT acta, cuit, fuente, boletin\n            FROM marcas\n            WHERE COALESCE(NULLIF(TRIM(denominacion), ''), NULLIF(TRIM(denominacion_inpi), '')) IS NULL\n              {filtro_lead}\n              -- Figurativa pura ya confirmada: no tiene texto, no se reintenta.\n              AND COALESCE(tipo, '') <> 'F'\n            ORDER BY (fuente = 'escaneo_directo') DESC, acta DESC\n            ")
        pendientes = cur.fetchall()
    conn.commit()
    if args.limit:
        pendientes = pendientes[:args.limit]
    print(f'Marcas sin nombre a revisar: {len(pendientes)}')
    if not pendientes:
        print('::notice::No hay marcas sin nombre pendientes.')
        registrar('backfill_denominacion.yml', {'revisadas': 0, 'nombres_recuperados': 0}, conn)
        conn.close()
        return
    s = crear_sesion()
    completadas = 0
    sin_texto = 0
    sin_texto_por_tipo: dict[str, list[str]] = {}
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
        try:
            r = _get_con_reintentos(lambda: s.post(f'{BASE}/MarcasConsultas/Resultado', headers={'Referer': f'{BASE}/MarcasConsultas/Grilla'}, data={'acta': acta}, timeout=30))
        except Exception as e:
            print(f'  [{i}/{len(pendientes)}] acta {acta}: error de conexión ({e})')
            bloqueadas += 1
            time.sleep(args.delay)
            continue
        if 'Web Page Blocked' in r.text or 'Attack ID' in r.text:
            bloqueadas += 1
            print(f'  [{i}/{len(pendientes)}] acta {acta}: bloqueado por el WAF, queda para la próxima')
            if bloqueadas >= 5 and completadas == 0:
                print('  5 bloqueos sin ningún éxito -- frenando esta corrida')
                break
            time.sleep(args.delay)
            continue
        dg = datos_generales_de_pagina(r.text)
        cuit = fila['cuit']
        if not cuit:
            m_cuit = RE_CUIT_SPAN.search(r.text)
            if m_cuit:
                c = ''.join((ch for ch in m_cuit.group(1) if ch.isdigit()))
                cuit = c if len(c) in (10, 11) else None
        nombre = dg['denominacion']
        origen = 'ficha'
        if not nombre:
            nombre = denominacion_por_webservice(cuit, acta)
            origen = 'webservice'
        columna = 'denominacion' if fila['fuente'] == 'escaneo_directo' or not fila['boletin'] else 'denominacion_inpi'
        with conn.cursor() as cur:
            cur.execute(f"\n                UPDATE marcas\n                SET {columna} = COALESCE(NULLIF(TRIM({columna}), ''), %s),\n                    tipo = COALESCE(NULLIF(tipo, ''), %s),\n                    fecha_presentacion = COALESCE(fecha_presentacion, %s),\n                    cuit = COALESCE(cuit, %s),\n                    actualizado_en = now()\n                WHERE acta = %s\n                ", (nombre, dg['tipo'], dg['fecha_presentacion'], cuit, acta))
        conn.commit()
        if nombre:
            completadas += 1
            print(f"  [{i}/{len(pendientes)}] acta {acta}: nombre recuperado ({origen}, tipo {dg['tipo'] or '?'})")
        else:
            sin_texto += 1
            sin_texto_por_tipo.setdefault(dg['tipo'] or '?', []).append(acta)
            print(f"  [{i}/{len(pendientes)}] acta {acta}: sin texto en ficha ni webservice (tipo {dg['tipo'] or '?'})")
        time.sleep(args.delay)
    registrar('backfill_denominacion.yml', {'revisadas': len(pendientes), 'nombres_recuperados': completadas, 'figurativas_sin_texto': sin_texto_por_tipo.get('F', []).__len__(), 'siguen': sin_texto - len(sin_texto_por_tipo.get('F', [])), 'bloqueos': bloqueadas}, conn)
    conn.close()
    resumen = f'Revisadas: {len(pendientes)}. Nombre recuperado: {completadas}. Sin texto (figurativa pura o todavía no cargada): {sin_texto}. Bloqueadas/error: {bloqueadas}.'
    print(f'::notice::{resumen}')
    for tipo, actas in sorted(sin_texto_por_tipo.items()):
        print(f"::notice::Sin nombre, tipo {tipo}: {len(actas)} -- ej.: {', '.join(actas[:8])}")
if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        print(f'::error::backfill_denominacion falló: {type(e).__name__}: {e}'.replace('\n', ' '))
        traceback.print_exc()
        sys.exit(1)
