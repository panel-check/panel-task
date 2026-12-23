import json
import os
import sys
import psycopg2
from runs import asegurar
CREAR_TABLA = "\nCREATE TABLE IF NOT EXISTS avisos_procesos (\n    id          BIGSERIAL PRIMARY KEY,\n    clave       TEXT NOT NULL,                       -- bloqueo | vista_sin_entender\n    datos       JSONB NOT NULL DEFAULT '{}'::jsonb,\n    corrida_url TEXT,\n    creado_en   TIMESTAMPTZ NOT NULL DEFAULT now(),\n    enviado_en  TIMESTAMPTZ,\n    intentos    INTEGER NOT NULL DEFAULT 0,\n    intentar_desde TIMESTAMPTZ NOT NULL DEFAULT now(),\n    error       TEXT\n);\nCREATE INDEX IF NOT EXISTS idx_avisos_procesos_pendientes ON avisos_procesos(intentar_desde) WHERE enviado_en IS NULL;\n"

def link_corrida() -> str:
    srv, repo, run = (os.environ.get(k) for k in ('GITHUB_SERVER_URL', 'GITHUB_REPOSITORY', 'GITHUB_RUN_ID'))
    return f'{srv}/{repo}/actions/runs/{run}' if srv and repo and run else ''

def dejar(clave: str, datos: dict) -> bool:
    dsn = os.environ.get('DATABASE_URL') or os.environ.get('DATABASE_PUBLIC_URL')
    if not dsn:
        print('::warning::Sin base: no se pudo dejar el aviso para el panel', file=sys.stderr)
        return False
    try:
        conn = psycopg2.connect(dsn, connect_timeout=15)
        try:
            with conn.cursor() as cur:
                asegurar(cur, CREAR_TABLA)
                cur.execute('INSERT INTO avisos_procesos (clave, datos, corrida_url) VALUES (%s, %s, %s)', (clave, json.dumps(datos, ensure_ascii=False, default=str), link_corrida()))
            conn.commit()
        finally:
            conn.close()
        print('Aviso anotado: el panel lo manda por mail.')
        return True
    except Exception as e:
        print(f'::warning::No se pudo dejar el aviso para el panel ({type(e).__name__})', file=sys.stderr)
        return False
