NOMBRE_NORMALIZADO_SQL = "upper(regexp_replace(translate(COALESCE(NULLIF(m.denominacion, ''), m.denominacion_inpi, ''),\n    'áéíóúüñÁÉÍÓÚÜÑ', 'aeiouunAEIOUUN'), '[^A-Za-z0-9]', '', 'g'))"
SQL_MARCAR = f"\nWITH base AS (\n    SELECT m.acta,\n           m.contactado IS TRUE AS contactado,\n           (m.tuvo_oposicion IS TRUE OR m.tuvo_vista IS TRUE) AS con_alerta,\n           COALESCE(cc.clave, NULLIF(trim(m.cuit), '')) AS titular,\n           {NOMBRE_NORMALIZADO_SQL} AS nombre\n    FROM marcas m\n    LEFT JOIN crm_claves cc ON cc.acta = m.acta\n    WHERE m.contactado IS TRUE OR m.tuvo_oposicion IS TRUE OR m.tuvo_vista IS TRUE\n),\na_marcar AS (\n    SELECT DISTINCT a.acta\n    FROM base a\n    JOIN base b ON b.contactado AND b.acta <> a.acta AND b.titular = a.titular AND b.nombre = a.nombre\n    WHERE NOT a.contactado AND a.con_alerta AND a.titular IS NOT NULL AND a.nombre <> ''\n)\nUPDATE marcas t SET contactado = true, contactado_en = COALESCE(t.contactado_en, now())\nFROM a_marcar x\nWHERE t.acta = x.acta AND t.contactado IS NOT TRUE\nRETURNING t.acta\n"

def marcar_por_misma_marca(conn, dry_run: bool=False) -> list:
    try:
        with conn.cursor() as cur:
            cur.execute(SQL_MARCAR)
            actas = sorted((r[0] for r in cur.fetchall()))
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
    except Exception as e:
        conn.rollback()
        print(f'No se pudieron marcar las contactadas por mismo nombre: {e}', flush=True)
        return []
    if actas:
        print(f"{('(DRY-RUN, no se guardó) ' if dry_run else '')}Marcadas como contactadas por tener el mismo nombre que una marca ya contactada del titular: {len(actas)} ({', '.join(actas[:30])}{('…' if len(actas) > 30 else '')})", flush=True)
    return actas
if __name__ == '__main__':
    import argparse
    import os
    import psycopg2
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    url = os.environ.get('DATABASE_URL')
    if not url:
        raise SystemExit('Falta DATABASE_URL')
    conexion = psycopg2.connect(url, options='-c jit=off')
    try:
        marcadas = marcar_por_misma_marca(conexion, dry_run=args.dry_run)
        print(f"Total: {len(marcadas)} actas{(' (dry-run: no se guardó nada)' if args.dry_run else '')}.")
    finally:
        conexion.close()
