import argparse
import os
import sys
import time
import traceback
import psycopg2
import psycopg2.extras
import guard
from runs import registrar
from core import calcular_lead_score, crear_sesion, existe_expediente, revisar_acta

def _leer_puntero(conn, desde: int | None) -> int:
    with conn.cursor() as cur:
        cur.execute('SELECT ultima_acta_confirmada FROM escaneo_actas WHERE id = 1')
        fila = cur.fetchone()
        cur.execute("SELECT COALESCE(MAX(acta::bigint), 0) FROM marcas WHERE fuente = 'escaneo_directo' AND acta ~ '^[0-9]+$'")
        max_escaneada = cur.fetchone()[0]
        if fila:
            return max(fila[0], max_escaneada)
        if max_escaneada:
            return max_escaneada
        if desde is not None:
            return desde
        cur.execute("SELECT COALESCE(MAX(acta::bigint), 0) FROM marcas WHERE acta ~ '^[0-9]+$'")
        return cur.fetchone()[0]

def _guardar_puntero(conn, ultima_acta_confirmada: int):
    with conn.cursor() as cur:
        cur.execute('\n            INSERT INTO escaneo_actas (id, ultima_acta_confirmada, actualizado_en)\n            VALUES (1, %s, now())\n            ON CONFLICT (id) DO UPDATE SET\n                ultima_acta_confirmada = EXCLUDED.ultima_acta_confirmada,\n                actualizado_en = now()\n            ', (ultima_acta_confirmada,))
    conn.commit()

def _guardar_lead(conn, acta: str, info: dict, score: int):
    with conn.cursor() as cur:
        cur.execute("\n            INSERT INTO marcas (\n                acta, boletin, clase, tipo, denominacion, fecha_presentacion,\n                titular, cuit, caracter, es_lead, email, email_apoderado,\n                lead_score, motivo_sin_email, fecha_publicacion, fuente\n            ) VALUES (\n                %s, NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'escaneo_directo'\n            )\n            ON CONFLICT (acta) DO UPDATE SET\n                -- Si por lo que sea ya existía (re-corrida, o el boletín se\n                -- adelantó), no pisamos nada -- este script solo agrega,\n                -- cargar_db.py es quien manda cuando hay boletín real.\n                actualizado_en = now()\n            ", (acta, info.get('clase'), info.get('tipo_formulario'), info.get('denominacion_formulario'), info.get('fecha_presentacion_formulario'), info.get('titular_formulario'), info.get('cuit'), info.get('caracter') or None, info.get('es_lead'), info.get('email') or None, info.get('email_apoderado') or None, score, info.get('motivo_sin_email') or None, info.get('fecha_publicacion')))
    conn.commit()

def _guardar_con_apoderado(conn, acta: str, info: dict):
    with conn.cursor() as cur:
        cur.execute("\n            INSERT INTO marcas (\n                acta, boletin, clase, tipo, denominacion, fecha_presentacion,\n                titular, cuit, caracter, es_lead, matricula_agente, lead_score, fuente\n            ) VALUES (%s, NULL, %s, %s, %s, %s, %s, %s, %s, false, %s, 0, 'escaneo_directo')\n            ON CONFLICT (acta) DO UPDATE SET actualizado_en = now()\n            ", (acta, info.get('clase'), info.get('tipo_formulario') or None, info.get('denominacion_formulario') or None, info.get('fecha_presentacion_formulario') or None, info.get('titular_formulario') or None, info.get('cuit') or None, info.get('caracter') or None, info.get('matricula_agente_inpi') or None))
    conn.commit()
SQL_SUMAR_ESCANEADAS_CON_AGENTE = "\n    INSERT INTO marcas (acta, boletin, clase, tipo, denominacion, fecha_presentacion, titular, cuit,\n                        caracter, es_lead, matricula_agente, lead_score, fuente)\n    SELECT s.acta, NULL, s.clase, NULLIF(s.tipo, ''), NULLIF(s.denominacion, ''), s.fecha_presentacion,\n           NULLIF(s.titular, ''), NULLIF(s.cuit, ''), s.caracter, false, NULLIF(s.matricula_agente, ''), 0, 'escaneo_directo'\n    FROM solicitudes_escaneadas s\n    WHERE s.es_lead IS FALSE AND s.caracter IS NOT NULL\n    ON CONFLICT (acta) DO NOTHING\n"

def _sumar_escaneadas_con_agente(conn):
    try:
        with conn.cursor() as cur:
            cur.execute(SQL_SUMAR_ESCANEADAS_CON_AGENTE)
            n = cur.rowcount
        conn.commit()
        if n:
            print(f'Se sumaron a Leads {n} solicitudes con agente que el escaneo ya tenía guardadas.')
    except Exception as e:
        conn.rollback()
        print(f'aviso: no se pudieron sumar las solicitudes con agente ya escaneadas ({type(e).__name__}: {e})')

def _guardar_solicitud_escaneada(conn, acta: str, info: dict):
    if info.get('caracter') is None:
        return
    try:
        with conn.cursor() as cur:
            cur.execute('\n                INSERT INTO solicitudes_escaneadas (acta, denominacion, tipo, clase, titular, cuit,\n                    fecha_presentacion, agente, matricula_agente, caracter, es_lead)\n                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)\n                ON CONFLICT (acta) DO UPDATE SET\n                    denominacion = COALESCE(EXCLUDED.denominacion, solicitudes_escaneadas.denominacion),\n                    tipo = COALESCE(EXCLUDED.tipo, solicitudes_escaneadas.tipo),\n                    clase = COALESCE(EXCLUDED.clase, solicitudes_escaneadas.clase),\n                    titular = COALESCE(EXCLUDED.titular, solicitudes_escaneadas.titular),\n                    cuit = COALESCE(EXCLUDED.cuit, solicitudes_escaneadas.cuit),\n                    agente = COALESCE(EXCLUDED.agente, solicitudes_escaneadas.agente),\n                    matricula_agente = COALESCE(EXCLUDED.matricula_agente, solicitudes_escaneadas.matricula_agente),\n                    caracter = EXCLUDED.caracter, es_lead = EXCLUDED.es_lead\n                ', (acta, info.get('denominacion_formulario') or None, info.get('tipo_formulario') or None, info.get('clase'), info.get('titular_formulario') or None, info.get('cuit') or None, info.get('fecha_presentacion_formulario') or None, info.get('agente_inpi') or None, info.get('matricula_agente_inpi') or None, info.get('caracter') or None, info.get('es_lead')))
        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f'  acta {acta}: no se pudo guardar en solicitudes_escaneadas ({type(e).__name__})')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--tope', type=int, default=3000)
    ap.add_argument('--max-minutes', type=float, default=None)
    ap.add_argument('--consecutivos-para-frenar', type=int, default=8)
    ap.add_argument('--delay', type=float, default=1.5)
    ap.add_argument('--desde', type=int, default=4797000)
    args = ap.parse_args()
    dsn = os.environ.get('DATABASE_URL') or os.environ.get('DATABASE_PUBLIC_URL')
    if not dsn:
        sys.exit('Falta DATABASE_URL (o DATABASE_PUBLIC_URL)')
    conn = psycopg2.connect(dsn)
    try:
        _sumar_escaneadas_con_agente(conn)
        ultima_confirmada = _leer_puntero(conn, args.desde)
        print(f'Último acta confirmada: {ultima_confirmada}. Probando hasta {args.tope} números siguientes...')
        s = crear_sesion()
        probadas = 0
        encontradas = 0
        leads_nuevos = 0
        leads_con_email = 0
        bloqueos = 0
        consecutivos_sin_existir = 0
        bloqueado_seguido = 0
        numero = ultima_confirmada
        ultimo_confirmado = ultima_confirmada
        inicio_corrida = time.time()
        huecos = []
        recuperadas = 0

        def _procesar(acta, _texto, leads_nuevos, leads_con_email):
            info = revisar_acta(s, acta, html_previo=_texto)
            _guardar_solicitud_escaneada(conn, acta, info)
            if info['es_lead'] is True and info.get('email'):
                score = calcular_lead_score({'matricula_agente': '', 'es_lead': True, 'email': info['email']})
                _guardar_lead(conn, acta, info, score)
                leads_nuevos += 1
                leads_con_email += 1
                print(f'  acta {acta}: LEAD nuevo detectado antes del boletín (score {score})')
            elif info['es_lead'] is True:
                score = calcular_lead_score({'matricula_agente': '', 'es_lead': True, 'email': ''})
                _guardar_lead(conn, acta, info, score)
                leads_nuevos += 1
                print(f"  acta {acta}: LEAD nuevo, sin email por ahora ({info.get('motivo_sin_email')})")
            elif info['es_lead'] is False and info.get('caracter'):
                try:
                    _guardar_con_apoderado(conn, acta, info)
                    print(f"  acta {acta}: con agente ({info.get('caracter')}, matrícula {info.get('matricula_agente_inpi') or 's/d'}): guardada en Leads")
                except Exception as e:
                    conn.rollback()
                    print(f'  acta {acta}: con agente, no se pudo guardar en Leads ({type(e).__name__}: {e})')
            else:
                print(f"  acta {acta}: no es lead (caracter={info.get('caracter') or 'sin confirmar'})")
            return (leads_nuevos, leads_con_email)
        while probadas < args.tope:
            if args.max_minutes and (time.time() - inicio_corrida) / 60 >= args.max_minutes:
                print(f'Se llegó al tope de {args.max_minutes:g} minutos: se sigue desde el puntero en la próxima corrida.')
                break
            if guard.debe_cortar():
                print('Se corta la corrida por bloqueos seguidos de INPI.')
                break
            numero += 1
            probadas += 1
            acta = str(numero)
            existe, _texto = existe_expediente(s, acta)
            if existe is None:
                print(f'  acta {acta}: INPI no respondió bien (bloqueo o página de error), reintento una vez')
                existe, _texto = existe_expediente(s, acta)
            if existe is None:
                bloqueado_seguido += 1
                bloqueos += 1
                print(f'  acta {acta}: INPI sigue sin responder bien (bloqueo o página de error), frenando esta corrida')
                break
            if not existe:
                consecutivos_sin_existir += 1
                huecos.append(acta)
                if consecutivos_sin_existir >= args.consecutivos_para_frenar:
                    print(f'  acta {acta}: no existe todavía ({consecutivos_sin_existir} seguidas) -- frenando')
                    break
                time.sleep(args.delay)
                continue
            consecutivos_sin_existir = 0
            ultimo_confirmado = numero
            encontradas += 1
            _guardar_puntero(conn, ultimo_confirmado)
            leads_nuevos, leads_con_email = _procesar(acta, _texto, leads_nuevos, leads_con_email)
            for hueco in huecos:
                time.sleep(args.delay)
                existe_h, texto_h = existe_expediente(s, hueco)
                if existe_h:
                    encontradas += 1
                    recuperadas += 1
                    print(f'  acta {hueco}: estaba como no encontrada y sí existe (INPI la había dado mal)')
                    leads_nuevos, leads_con_email = _procesar(hueco, texto_h, leads_nuevos, leads_con_email)
                elif existe_h is None:
                    print(f'  acta {hueco}: sigue sin poder confirmarse (queda para el boletín)')
            huecos = []
            time.sleep(args.delay)
        _guardar_puntero(conn, ultimo_confirmado)
        resumen = f'Probadas: {probadas}. Actas nuevas encontradas: {encontradas}. Leads nuevos guardados: {leads_nuevos}. Puntero quedó en acta {ultimo_confirmado}. Recuperadas de huecos: {recuperadas}.'
        print(f'::notice::{resumen}')
        print(f'\n{resumen}')
        registrar('escanear_actas.yml', {'actas_probadas': probadas, 'actas_nuevas': encontradas, 'leads_nuevos': leads_nuevos, 'leads_con_email': leads_con_email, 'con_agente': encontradas - leads_nuevos, 'bloqueos': bloqueos, 'ultima_acta': str(ultimo_confirmado)}, conn)
    finally:
        conn.close()
if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        linea = f'{type(e).__name__}: {e}'.replace('\n', ' ')
        print(f'::error::escanear_actas_nuevas falló: {linea}')
        traceback.print_exc()
        sys.exit(1)
