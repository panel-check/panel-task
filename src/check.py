import argparse
import os
import sys
import time
import psycopg2
import guard
from runs import asegurar, registrar
from same import marcar_por_misma_marca
import psycopg2.extras
from check_detail import ESTADOS_CERRADOS, clasificar_estado_oposicion, consultar_expediente, titular_con_representante
from core import buscar_archivos_grilla, buscar_fila_oposicion, crear_sesion, descargar_formulario_oposicion
HITOS = (10, 23, 33)
VENTANA_BUSQUEDA_HASTA = 35
RECHEQUEO_DIARIO_HASTA = 33
RECHEQUEO_CADA_3_HASTA = 60
_CERRADOS_SQL = ', '.join((f"'{e}'" for e in ESTADOS_CERRADOS))
SQL_PENDIENTES = f"\n    SELECT acta, titular, fecha_publicacion,\n           (CURRENT_DATE - fecha_publicacion) AS edad,\n           oponente_nombre, tuvo_oposicion\n    FROM marcas\n    WHERE es_lead = true\n      AND fecha_publicacion IS NOT NULL\n      AND fecha_publicacion <= CURRENT_DATE - {HITOS[0]}\n      AND (\n        -- Búsqueda de oposiciones: solo dentro del plazo. Un boletín que salió hace más\n        -- de VENTANA_BUSQUEDA_HASTA días ya no puede recibir oposiciones, así que no\n        -- entra en el proceso diario (se puede buscar a mano desde /boletines).\n        (fecha_publicacion >= CURRENT_DATE - {VENTANA_BUSQUEDA_HASTA} AND (\n          COALESCE(opo_chequeos, 0) < 1\n          OR (COALESCE(opo_chequeos, 0) < 2 AND fecha_publicacion <= CURRENT_DATE - {HITOS[1]})\n          OR (COALESCE(opo_chequeos, 0) < 3 AND fecha_publicacion <= CURRENT_DATE - {HITOS[2]})\n        ))\n        -- Seguimiento de una oposición YA detectada (cambia de estado hasta que se resuelve)\n        OR (\n          tuvo_oposicion IS TRUE\n          AND contactado IS NOT TRUE\n          AND no_contactar_en IS NULL  -- «No contactar» del panel (12/11/2026)\n          AND representacion_posterior_oposicion IS NOT TRUE\n          AND oposicion_atendida IS NOT TRUE\n          AND COALESCE(estado_oposicion, '') NOT IN ({_CERRADOS_SQL})\n          AND (\n            -- oposición detectada antes de que existiera el estado: se completa una vez\n            estado_oposicion IS NULL\n            OR (\n              fecha_publicacion > CURRENT_DATE - {RECHEQUEO_CADA_3_HASTA}\n              AND (\n                opo_ultimo_chequeo_en IS NULL\n                OR opo_ultimo_chequeo_en::date <= CURRENT_DATE - (\n                     CASE WHEN fecha_publicacion > CURRENT_DATE - {RECHEQUEO_DIARIO_HASTA} THEN 1 ELSE 3 END)\n              )\n            )\n          )\n        )\n      )\n    ORDER BY CASE WHEN fecha_publicacion > CURRENT_DATE - {RECHEQUEO_CADA_3_HASTA} THEN 0 ELSE 1 END,\n             fecha_publicacion DESC\n"
SQL_DE_BOLETIN = '\n    SELECT acta, titular, fecha_publicacion,\n           (CURRENT_DATE - fecha_publicacion) AS edad,\n           oponente_nombre, tuvo_oposicion\n    FROM marcas\n    WHERE es_lead = true\n      AND fecha_publicacion IS NOT NULL\n      AND boletin = %s\n    -- Primero los que hace más tiempo no se miran (12/11/2026): si una corrida se corta por la hora,\n    -- la siguiente sigue por los que quedaron sin revisar en vez de empezar otra vez por los mismos.\n    ORDER BY opo_ultimo_chequeo_en NULLS FIRST, acta\n'
CARACTER_APODERADO = 'Apoderado/gestor (se sumó tras la oposición)'
SQL_PASAR_A_APODERADO = "\n    UPDATE marcas\n    SET es_lead = false,\n        caracter = '" + CARACTER_APODERADO + "',\n        lead_score = (CASE WHEN TRIM(COALESCE(matricula_agente, '')) IN ('', 'Part.') THEN 50 ELSE 0 END)\n                     - 100 + (CASE WHEN COALESCE(email, '') <> '' THEN 20 ELSE 0 END),\n        actualizado_en = now()\n    WHERE es_lead IS TRUE AND representacion_posterior_oposicion IS TRUE\n"
SQL_VOLVER_A_LEAD = "\n    UPDATE marcas\n    SET es_lead = true,\n        caracter = '',\n        representacion_posterior_oposicion = false,\n        detalle_representacion_posterior = NULL,\n        lead_score = (CASE WHEN TRIM(COALESCE(matricula_agente, '')) IN ('', 'Part.') THEN 50 ELSE 0 END)\n                     + 50 + (CASE WHEN COALESCE(email, '') <> '' THEN 20 ELSE 0 END),\n        actualizado_en = now()\n    WHERE acta = %s AND es_lead IS FALSE AND caracter = '" + CARACTER_APODERADO + "'\n      AND con_gestor_manual IS NOT TRUE\n"
NUEVAS_COLUMNAS = (('opo_chequeos', 'INTEGER'), ('opo_ultimo_chequeo_en', 'TIMESTAMPTZ'), ('oposicion_detectada_en', 'TIMESTAMPTZ'), ('oposicion_atendida', 'BOOLEAN'), ('oposicion_atendida_en', 'TIMESTAMPTZ'), ('oposicion_atendida_por', 'TEXT'), ('estado_oposicion', 'TEXT'), ('estado_oposicion_detalle', 'TEXT'), ('estado_oposicion_en', 'TIMESTAMPTZ'), ('oposicion_sirve', 'BOOLEAN'), ('oposicion_fecha_presentacion', 'DATE'), ('oposicion_fecha_notificacion', 'DATE'), ('oposicion_fecha_vencimiento', 'DATE'), ('oposicion_fecha_levantamiento', 'DATE'), ('oposicion_agente_oponente', 'TEXT'), ('oposicion_posible_apoderado', 'BOOLEAN'), ('contactado', 'BOOLEAN'), ('con_gestor_manual', 'BOOLEAN'), ('estado_oposicion_version', 'INTEGER'))
SQL_COLUMNA_BOLETIN = 'ALTER TABLE boletines ADD COLUMN IF NOT EXISTS oposiciones_buscadas_en TIMESTAMPTZ'

def hito_por_edad(edad: int) -> int:
    return sum((1 for h in HITOS if edad >= h))

def asegurar_columnas(conn):
    with conn.cursor() as cur:
        for col, tipo in NUEVAS_COLUMNAS:
            asegurar(cur, f'ALTER TABLE marcas ADD COLUMN IF NOT EXISTS {col} {tipo}')
        asegurar(cur, SQL_COLUMNA_BOLETIN)
    conn.commit()

def reverificar_apoderados(conn, args):
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute('\n            SELECT acta FROM marcas\n            WHERE es_lead IS FALSE AND caracter = %s AND con_gestor_manual IS NOT TRUE\n            ORDER BY acta\n            ', (CARACTER_APODERADO,))
        actas = [r['acta'] for r in cur.fetchall()]
    print(f"Leads pasados a 'apoderado/gestor' por la Grilla Digital a reverificar: {len(actas)}")
    s = crear_sesion()
    volvieron = confirmados = sin_consulta = 0
    for i, acta in enumerate(actas, 1):
        if guard.debe_cortar():
            print('Se corta por bloqueos seguidos de INPI: el resto queda para otra corrida.')
            break
        exp = consultar_expediente(s, acta)
        if exp.get('bloqueado'):
            sin_consulta += 1
            time.sleep(args.delay)
            continue
        if titular_con_representante(exp):
            confirmados += 1
            print(f'  [{i}/{len(actas)}] acta {acta}: el titular sí tiene representante, queda como está')
        else:
            volvieron += 1
            print(f'  [{i}/{len(actas)}] acta {acta}: el titular sigue sin representante -> vuelve a ser lead')
            if not args.dry_run:
                with conn.cursor() as cur:
                    cur.execute(SQL_VOLVER_A_LEAD, (acta,))
                    cur.execute('UPDATE marcas SET estado_oposicion = NULL, oposicion_posible_apoderado = true, opo_ultimo_chequeo_en = NULL WHERE acta = %s', (acta,))
                conn.commit()
        time.sleep(args.delay)
    print(f"\nVuelven a ser lead: {volvieron}{(' (dry-run: no se escribió nada)' if args.dry_run else '')}. Confirmados con representante: {confirmados}. Sin poder consultar: {sin_consulta}.")

def main():
    ap = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--max-minutes', type=float, default=None)
    ap.add_argument('--delay', type=float, default=1.5)
    ap.add_argument('--limit', type=int, default=None)
    ap.add_argument('--boletin', default=None)
    ap.add_argument('--reverificar-apoderados', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    dsn = os.environ.get('DATABASE_URL')
    if not dsn:
        sys.exit('Falta la variable de entorno DATABASE_URL')
    inicio = time.time()
    conn = psycopg2.connect(dsn)
    try:
        asegurar_columnas(conn)
        if args.reverificar_apoderados:
            reverificar_apoderados(conn, args)
            return
        with conn.cursor() as cur:
            cur.execute('\n                UPDATE marcas\n                SET opo_chequeos = CASE WHEN revisado_oposicion_en IS NOT NULL THEN 3 ELSE 0 END\n                WHERE opo_chequeos IS NULL AND es_lead = true\n                ')
            cur.execute("\n                UPDATE marcas\n                SET oposicion_atendida    = CASE WHEN oposicion_atendida_por LIKE 'sistema:%' THEN NULL ELSE oposicion_atendida END,\n                    oposicion_atendida_en = CASE WHEN oposicion_atendida_por LIKE 'sistema:%' THEN NULL ELSE oposicion_atendida_en END,\n                    oposicion_atendida_por = CASE WHEN oposicion_atendida_por LIKE 'sistema:%' THEN NULL ELSE oposicion_atendida_por END,\n                    estado_oposicion = NULL, oposicion_sirve = NULL\n                WHERE estado_oposicion IS NOT NULL AND estado_oposicion <> 'con_apoderado'\n                  AND COALESCE(estado_oposicion_version, 1) < 2\n                ")
            if cur.rowcount:
                print(f'Oposiciones clasificadas con la versión anterior que se vuelven a revisar: {cur.rowcount}')
            cur.execute(SQL_PASAR_A_APODERADO)
            if cur.rowcount:
                print(f"Leads que pasaron a 'apoderado/gestor' (dejan de ser leads y de revisarse): {cur.rowcount}")
        conn.commit()
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            if args.boletin:
                cur.execute(SQL_DE_BOLETIN, (args.boletin,))
            else:
                cur.execute(SQL_PENDIENTES)
            pendientes = cur.fetchall()
        pendientes_todos = pendientes
        if args.limit:
            pendientes = pendientes[:args.limit]
        if args.boletin:
            print(f'Búsqueda manual de oposiciones en el boletín {args.boletin}: {len(pendientes)} leads')
        else:
            print(f'Leads con revisión de oposición pendiente (hitos {HITOS[0]}/{HITOS[1]}/{HITOS[2]} días + rechequeos): {len(pendientes)}')
        s = crear_sesion()
        con_oposicion = 0
        pasados_a_apoderado = 0
        revisadas = 0
        sin_consulta = 0
        por_estado: dict[str, int] = {}
        cortada = False
        for i, fila in enumerate(pendientes, 1):
            if args.max_minutes and (time.time() - inicio) / 60 >= args.max_minutes:
                print(f'Se llegó al tope de {args.max_minutes:g} minutos: el resto sigue en la próxima corrida.')
                cortada = True
                break
            if guard.debe_cortar():
                print('Se corta la corrida por bloqueos seguidos de INPI: el resto sigue en la próxima.')
                cortada = True
                break
            revisadas += 1
            edad = int(fila['edad'])
            acta = fila['acta']
            fecha_pub = fila['fecha_publicacion'].isoformat()
            archivos = buscar_archivos_grilla(s, acta)
            if not archivos:
                sin_consulta += 1
                print(f'  [{i}/{len(pendientes)}] acta {acta}: no se pudo consultar Grilla Digital, reintento en la próxima corrida')
                conn.commit()
                time.sleep(args.delay)
                continue
            fila_opo = buscar_fila_oposicion(archivos, fecha_pub)
            if args.boletin or fila_opo or fila.get('tuvo_oposicion') or (hito_por_edad(edad) >= len(HITOS)):
                exp = consultar_expediente(s, acta)
                if exp.get('bloqueado'):
                    sin_consulta += 1
                    print(f'  [{i}/{len(pendientes)}] acta {acta}: INPI bloqueó la consulta del expediente, reintento en la próxima corrida')
                    conn.commit()
                    time.sleep(args.delay)
                    continue
                if exp.get('error_lectura'):
                    print(f'  [{i}/{len(pendientes)}] acta {acta}: aviso: no se pudo leer del todo la tabla de oposiciones del expediente')
            else:
                exp = {'oposiciones': [], 'vistas': [], 'titular_caracter': '', 'titular_agente': '', 'titular_matricula': '', 'error_lectura': False}
            est = clasificar_estado_oposicion(exp, archivos, fecha_pub)
            estado = est['estado']
            tuvo_oposicion = estado != 'sin_oposicion'
            por_estado[estado] = por_estado.get(estado, 0) + 1
            detalle = f"{fila_opo.get('Fecha', '')} - {fila_opo.get('Indice', '')} - {fila_opo.get('Referencia', '')}" if fila_opo else ''
            detalle_rico = {}
            if fila_opo and (not fila.get('oponente_nombre')) and ('OPO' in (fila_opo.get('Referencia') or '').upper()):
                detalle_rico = descargar_formulario_oposicion(s, archivos, fila_opo, acta_propia=acta)
            representacion_posterior = est['representacion_confirmada'] if tuvo_oposicion else None
            detalle_representacion = est['detalle'] if est['representacion_confirmada'] else None
            cerrada = estado in ESTADOS_CERRADOS
            revisado_en = 'now()' if not tuvo_oposicion and edad >= HITOS[-1] or cerrada else None
            hito = hito_por_edad(edad)
            auto_atendida = estado in ('contestada', 'levantada')
            with conn.cursor() as cur:
                cur.execute(f"\n                    UPDATE marcas\n                    SET tuvo_oposicion = %s, detalle_oposicion = %s,\n                        revisado_oposicion_en = {revisado_en or 'revisado_oposicion_en'},\n                        opo_chequeos = GREATEST(COALESCE(opo_chequeos, 0), %s),\n                        opo_ultimo_chequeo_en = now(),\n                        oposicion_detectada_en = CASE WHEN %s THEN COALESCE(oposicion_detectada_en, now())\n                                                      ELSE oposicion_detectada_en END,\n                        oponente_nombre = COALESCE(%s, oponente_nombre),\n                        oponente_tipo_doc = COALESCE(%s, oponente_tipo_doc),\n                        oponente_numero_doc = COALESCE(%s, oponente_numero_doc),\n                        oponente_cuit = COALESCE(%s, oponente_cuit),\n                        fundamento_oposicion = COALESCE(%s, fundamento_oposicion),\n                        actas_marca_oponente = COALESCE(%s, actas_marca_oponente),\n                        marca_oponente_denominacion = COALESCE(%s, marca_oponente_denominacion),\n                        marca_oponente_numero_registro = COALESCE(%s, marca_oponente_numero_registro),\n                        representacion_posterior_oposicion = %s,\n                        detalle_representacion_posterior = %s,\n                        estado_oposicion = %s,\n                        estado_oposicion_version = 2,\n                        estado_oposicion_detalle = %s,\n                        estado_oposicion_en = now(),\n                        oposicion_sirve = %s,\n                        oposicion_fecha_presentacion = %s,\n                        oposicion_fecha_notificacion = %s,\n                        oposicion_fecha_vencimiento = %s,\n                        oposicion_fecha_levantamiento = %s,\n                        oposicion_agente_oponente = %s,\n                        oposicion_posible_apoderado = %s,\n                        oposicion_atendida = CASE WHEN %s THEN true ELSE oposicion_atendida END,\n                        oposicion_atendida_en = CASE WHEN %s AND oposicion_atendida IS NOT TRUE THEN now()\n                                                     ELSE oposicion_atendida_en END,\n                        oposicion_atendida_por = CASE WHEN %s AND oposicion_atendida IS NOT TRUE THEN %s\n                                                      ELSE oposicion_atendida_por END\n                    WHERE acta = %s\n                    ", (tuvo_oposicion, detalle or None if tuvo_oposicion else None, hito, tuvo_oposicion, detalle_rico.get('oponente_nombre'), detalle_rico.get('oponente_tipo_doc'), detalle_rico.get('oponente_numero_doc'), detalle_rico.get('oponente_cuit'), detalle_rico.get('fundamento_oposicion'), detalle_rico.get('actas_marca_oponente'), detalle_rico.get('marca_oponente_denominacion'), detalle_rico.get('marca_oponente_numero_registro'), representacion_posterior, detalle_representacion, estado if tuvo_oposicion else None, est['detalle'] or None, est['sirve'], est['presentacion'], est['notificacion'], est['vencimiento'], est['levantamiento'], est['agente_oponente'], est['posible_apoderado'] if tuvo_oposicion else None, auto_atendida, auto_atendida, auto_atendida, f'sistema: {estado}', acta))
            if representacion_posterior:
                with conn.cursor() as cur:
                    cur.execute(SQL_PASAR_A_APODERADO + ' AND acta = %s', (acta,))
                pasados_a_apoderado += 1
            conn.commit()
            if tuvo_oposicion:
                con_oposicion += 1
                extra = ' (el titular ya tiene representante: deja de ser lead)' if representacion_posterior else ''
                print(f'  [{i}/{len(pendientes)}] acta {acta}: OPOSICIÓN/VISTA — {estado}{extra}')
            else:
                print(f'  [{i}/{len(pendientes)}] acta {acta}: sin oposición')
            time.sleep(args.delay)
        print(f'\nRevisadas: {revisadas - sin_consulta} de {len(pendientes)} pendientes ({sin_consulta} sin poder consultar). Con oposición/vista detectada: {con_oposicion}.')
        if por_estado:
            print('Por estado: ' + ', '.join((f'{k}={v}' for k, v in sorted(por_estado.items()))))
        if args.boletin:
            if cortada or sin_consulta or len(pendientes) < len(pendientes_todos):
                print('La búsqueda manual no llegó a revisar todos los leads: no se anota la fecha en /boletines.')
            else:
                with conn.cursor() as cur:
                    cur.execute('UPDATE boletines SET oposiciones_buscadas_en = now() WHERE numero = %s', (args.boletin,))
                conn.commit()
        marcar_por_misma_marca(conn)
        registrar('revisar_oposiciones.yml', {'revisadas': revisadas - sin_consulta, 'con_oposicion': con_oposicion, 'sin_oposicion': revisadas - sin_consulta - con_oposicion, 'pendientes_al_arrancar': len(pendientes), 'pasados_a_apoderado': pasados_a_apoderado}, conn)
    finally:
        conn.close()
if __name__ == '__main__':
    main()
