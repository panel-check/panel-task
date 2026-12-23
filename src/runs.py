import json
import os
import sys
import psycopg2
CREAR_TABLA = "\nCREATE TABLE IF NOT EXISTS registro_corridas (\n    id          BIGSERIAL PRIMARY KEY,\n    proceso     TEXT NOT NULL,\n    creado_en   TIMESTAMPTZ NOT NULL DEFAULT now(),\n    metricas    JSONB NOT NULL DEFAULT '{}'::jsonb,\n    run_id      TEXT,\n    run_url     TEXT\n);\nCREATE INDEX IF NOT EXISTS idx_registro_corridas_proceso ON registro_corridas(proceso, creado_en DESC);\n"

def asegurar(cur, sql: str) -> None:
    if cur.connection.autocommit:
        try:
            cur.execute(sql)
        except psycopg2.errors.InsufficientPrivilege:
            pass
        return
    cur.execute('SAVEPOINT asegurar')
    try:
        cur.execute(sql)
        cur.execute('RELEASE SAVEPOINT asegurar')
    except psycopg2.errors.InsufficientPrivilege:
        cur.execute('ROLLBACK TO SAVEPOINT asegurar')

def registrar(proceso: str, metricas: dict, conn=None) -> None:
    run_id = os.environ.get('GITHUB_RUN_ID')
    run_url = None
    if run_id and os.environ.get('GITHUB_REPOSITORY'):
        servidor = os.environ.get('GITHUB_SERVER_URL', 'https://github.com')
        run_url = f"{servidor}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run_id}"
    limpio = {k: int(v) if isinstance(v, bool) else v for k, v in metricas.items() if v is not None}
    propia = conn is None
    try:
        if propia:
            dsn = os.environ.get('DATABASE_URL') or os.environ.get('DATABASE_PUBLIC_URL')
            if not dsn:
                return
            conn = psycopg2.connect(dsn)
        with conn.cursor() as cur:
            asegurar(cur, CREAR_TABLA)
            cur.execute('INSERT INTO registro_corridas (proceso, metricas, run_id, run_url) VALUES (%s, %s, %s, %s)', (proceso, json.dumps(limpio), run_id, run_url))
        conn.commit()
    except Exception as e:
        print(f'::warning::No se pudo guardar el registro de la corrida ({type(e).__name__}: {e})', file=sys.stderr)
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        if propia and conn is not None:
            try:
                conn.close()
            except Exception:
                pass
