import argparse
import csv
import os
import re
import sys
import psycopg2
from runs import registrar
from psycopg2.extras import execute_values

def parse_fecha(fecha_str: str):
    import re
    m = re.match('(\\d{2})/(\\d{2})/(\\d{4})\\s+([\\d:.]+)', fecha_str or '')
    if not m:
        return None
    d, mo, y, hms = m.groups()
    return f'{y}-{mo}-{d} {hms}'

def parse_bool(valor: str):
    if valor is None:
        return None
    v = valor.strip()
    if v == 'True':
        return True
    if v == 'False':
        return False
    return None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--in', dest='in_path', required=True)
    ap.add_argument('--boletin', required=True)
    ap.add_argument('--fecha')
    ap.add_argument('--pdf-url', default=None)
    args = ap.parse_args()
    dsn = os.environ.get('DATABASE_URL')
    if not dsn:
        sys.exit('Falta la variable de entorno DATABASE_URL')
    if args.fecha:
        m = re.fullmatch('(\\d{1,2})/(\\d{1,2})/(\\d{4})', args.fecha.strip())
        if m:
            args.fecha = f'{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}'
    with open(args.in_path, encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    if not rows:
        sys.exit(f'{args.in_path} está vacío, nada para cargar')
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            esquema = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'db', 'schema.sql')
            if os.path.exists(esquema):
                with open(esquema) as f:
                    cur.execute(f.read())
            cur.execute("\n                INSERT INTO boletines (numero, fecha, pdf_url, total_marcas, estado)\n                VALUES (%s, %s, %s, %s, 'procesado')\n                ON CONFLICT (numero) DO UPDATE SET\n                    fecha = COALESCE(EXCLUDED.fecha, boletines.fecha),\n                    total_marcas = EXCLUDED.total_marcas,\n                    estado = 'procesado',\n                    procesado_en = now()\n                ", (args.boletin, args.fecha, args.pdf_url, len(rows)))
            actas_boletin = [r['acta'] for r in rows]
            cur.execute("SELECT COUNT(*) FROM marcas WHERE acta = ANY(%s) AND fuente = 'escaneo_directo'", (actas_boletin,))
            ya_por_escaneo = cur.fetchone()[0]
            valores = [(r['acta'], args.boletin, int(r['clase']) if r.get('clase') else None, r.get('tipo'), r.get('denominacion') or None, r.get('denominacion_inpi') or None, parse_fecha(r.get('fecha')), r.get('titular'), r.get('pais'), r.get('cuit') or None, r.get('matricula_agente') or None, r.get('link'), r.get('caracter') or None, parse_bool(r.get('es_lead')), r.get('email') or None, r.get('email_apoderado') or None, int(r['lead_score']) if r.get('lead_score') else 0, r.get('motivo_sin_email') or None, r.get('fecha_publicacion') or None) for r in rows]
            execute_values(cur, '\n                INSERT INTO marcas (\n                    acta, boletin, clase, tipo, denominacion, denominacion_inpi,\n                    fecha_presentacion, titular, pais, cuit, matricula_agente, link,\n                    caracter, es_lead, email, email_apoderado, lead_score, motivo_sin_email,\n                    fecha_publicacion\n                ) VALUES %s\n                ON CONFLICT (acta) DO UPDATE SET\n                    -- Agregado el 30/09/2026: boletin/clase/tipo/denominacion/\n                    -- titular/pais/link/fecha_presentacion antes NO estaban en\n                    -- este UPDATE (quedaban "de una sola escritura"). Eso rompía\n                    -- al escaneo directo de actas (escanear_actas_nuevas.py):\n                    -- carga el acta con boletin=NULL apenas se detecta (semanas\n                    -- antes de publicarse), y cuando el boletín real la alcanzaba\n                    -- se perdía la referencia para siempre. Con COALESCE(EXCLUDED, marcas)\n                    -- el boletín "real" (que siempre trae estos datos) los\n                    -- completa/corrige sin perder nada si por algún motivo\n                    -- viniera vacío en esta corrida puntual.\n                    -- Pedido el 17/10/2026: una marca contactada mientras era pre-boletín\n                    -- (marcas.boletin IS NULL) vuelve a «sin contactar» cuando el boletín la\n                    -- alcanza, para que el equipo la vea como novedad (marca publicada). Se\n                    -- guarda en contactado_prebol_en cuándo se la había contactado. Solo pasa\n                    -- en el momento del paso a boletín: reimportar un boletín viejo (la marca\n                    -- ya tiene boletin) no toca `contactado`. Las tres columnas se leen con los\n                    -- valores de antes del UPDATE, así que el orden de las asignaciones no importa.\n                    contactado_prebol_en = CASE\n                        WHEN marcas.boletin IS NULL AND EXCLUDED.boletin IS NOT NULL AND marcas.contactado IS TRUE\n                        THEN COALESCE(marcas.contactado_en, now()) ELSE marcas.contactado_prebol_en END,\n                    contactado_en = CASE\n                        WHEN marcas.boletin IS NULL AND EXCLUDED.boletin IS NOT NULL AND marcas.contactado IS TRUE\n                        THEN NULL ELSE marcas.contactado_en END,\n                    contactado = CASE\n                        WHEN marcas.boletin IS NULL AND EXCLUDED.boletin IS NOT NULL AND marcas.contactado IS TRUE\n                        THEN false ELSE marcas.contactado END,\n                    boletin = COALESCE(EXCLUDED.boletin, marcas.boletin),\n                    clase = COALESCE(EXCLUDED.clase, marcas.clase),\n                    tipo = COALESCE(EXCLUDED.tipo, marcas.tipo),\n                    denominacion = COALESCE(EXCLUDED.denominacion, marcas.denominacion),\n                    titular = COALESCE(EXCLUDED.titular, marcas.titular),\n                    pais = COALESCE(EXCLUDED.pais, marcas.pais),\n                    link = COALESCE(EXCLUDED.link, marcas.link),\n                    fecha_presentacion = COALESCE(EXCLUDED.fecha_presentacion, marcas.fecha_presentacion),\n                    -- COALESCE: si el webservice falló en esta corrida, no borrar\n                    -- un nombre ya recuperado (por escaneo o backfill_denominacion.py).\n                    denominacion_inpi = COALESCE(EXCLUDED.denominacion_inpi, marcas.denominacion_inpi),\n                    -- No pisar un CUIT que ya teníamos con NULL si esta corrida\n                    -- no lo pudo encontrar (webservice de INPI es flaky, o esta\n                    -- fila no es M/F y nunca intenta buscarlo).\n                    cuit = COALESCE(EXCLUDED.cuit, marcas.cuit),\n                    matricula_agente = EXCLUDED.matricula_agente,\n                    -- Un lead que ya pasó a "apoderado/gestor" tras una oposición\n                    -- (revisar_oposiciones.py), o que se marcó a mano como "tiene gestor"\n                    -- desde la ficha, no vuelve a ser lead si se reimporta el boletín.\n                    caracter = CASE WHEN (marcas.representacion_posterior_oposicion IS TRUE OR marcas.con_gestor_manual IS TRUE)\n                                    THEN marcas.caracter ELSE EXCLUDED.caracter END,\n                    es_lead = CASE WHEN (marcas.representacion_posterior_oposicion IS TRUE OR marcas.con_gestor_manual IS TRUE)\n                                   THEN marcas.es_lead ELSE EXCLUDED.es_lead END,\n                    email = EXCLUDED.email,\n                    email_apoderado = EXCLUDED.email_apoderado,\n                    lead_score = CASE WHEN (marcas.representacion_posterior_oposicion IS TRUE OR marcas.con_gestor_manual IS TRUE)\n                                      THEN marcas.lead_score ELSE EXCLUDED.lead_score END,\n                    motivo_sin_email = EXCLUDED.motivo_sin_email,\n                    -- fecha_publicacion tampoco se pisa con NULL: no cambia con\n                    -- el tiempo, así que si ya la teníamos no hace falta perderla.\n                    fecha_publicacion = COALESCE(EXCLUDED.fecha_publicacion, marcas.fecha_publicacion),\n                    actualizado_en = now()\n                    -- "fuente" NO se toca acá a propósito: si el acta ya existía\n                    -- por el escaneo directo, queremos que siga diciendo\n                    -- \'escaneo_directo\' (para poder medir cuánto adelantamos el\n                    -- contacto) aunque el boletín la vuelva a cargar.\n                    -- `contactado` solo se toca en el paso de pre-boletín a boletín (arriba).\n                    -- tuvo_oposicion / detalle_oposicion / revisado_oposicion_en NO\n                    -- se tocan acá a propósito: los administra únicamente\n                    -- scripts/revisar_oposiciones.py. Si el pipeline reprocesa un\n                    -- boletín viejo no debe pisar un resultado ya detectado.\n                    -- Mismo criterio para estado_tramite / fecha_concesion /\n                    -- numero_disposicion / fecha_vencimiento_marca: los administra\n                    -- únicamente scripts/revisar_estado.py.\n                ', valores)
        conn.commit()
        print(f'Cargadas/actualizadas {len(rows)} marcas del boletín {args.boletin}.')
        leads = sum((1 for r in rows if parse_bool(r.get('es_lead')) is True))
        registrar('pipeline.yml', {'boletines': 1, 'marcas_cargadas': len(rows), 'leads': leads, 'leads_con_email': sum((1 for r in rows if parse_bool(r.get('es_lead')) is True and r.get('email'))), 'sin_verificar': sum((1 for r in rows if parse_bool(r.get('es_lead')) is None)), 'ya_detectados_por_escaneo': ya_por_escaneo, 'boletin': args.boletin}, conn)
    finally:
        conn.close()
if __name__ == '__main__':
    main()
