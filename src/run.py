import datetime
import os
import re
import subprocess
import sys
import tempfile
import time
HERE = os.path.dirname(os.path.abspath(__file__))
KEEP = 400000
REASONS = (('password authentication', 'password rejected'), ('role', 'user rejected'), ('translate host', 'host not found'), ('does not exist', 'database name not found'), ('permission denied', 'permission denied'), ('timeout', 'timeout'), ('refused', 'connection refused'), ('invalid', 'malformed address'), ('missing', 'malformed address'))

def save(row, name, code, text):
    import psycopg2
    try:
        conn = psycopg2.connect(os.environ['DATABASE_URL'], connect_timeout=15)
        try:
            with conn.cursor() as cur:
                if row is None:
                    cur.execute('INSERT INTO tareas_registros (tarea, corrida, salida, codigo) VALUES (%s, %s, %s, %s) RETURNING id', (name, os.environ.get('GITHUB_RUN_ID'), text, code))
                    row = cur.fetchone()[0]
                else:
                    cur.execute('UPDATE tareas_registros SET salida = %s, codigo = %s, actualizado_en = now() WHERE id = %s', (text, code, row))
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        text_ = str(e).lower()
        why = next((w for k, w in REASONS if k in text_), type(e).__name__)
        print(f'log not saved: {why}', file=sys.stderr)
    return row

def main():
    emit = '--emit' in sys.argv[1:2]
    name, *args = sys.argv[2 if emit else 1:]
    for k in ('DATABASE_URL', 'RELAY_URL', 'RELAY_KEY', 'APIFY_TOKEN'):
        if k in os.environ:
            os.environ[k] = os.environ[k].strip().strip('"\'`').strip()
    if not re.search('@[^/]+/\\w+', os.environ.get('DATABASE_URL', '')):
        print('address: nothing after the port', file=sys.stderr)
    env = {k: v for k, v in os.environ.items() if k not in ('GITHUB_STEP_SUMMARY', 'GITHUB_OUTPUT', 'GITHUB_ENV')}
    env.update(PYTHONPATH=os.path.join(HERE, 'site'), PYTHONUNBUFFERED='1', INPI_RELAY_URL=env.pop('RELAY_URL', ''), INPI_RELAY_CLAVE=env.pop('RELAY_KEY', ''))
    start, row = (time.time(), None)
    with tempfile.TemporaryFile() as log, tempfile.TemporaryFile() as out:
        p = subprocess.Popen([sys.executable, os.path.join(HERE, name + '.py'), *args], env=env, stdout=out if emit else log, stderr=log)

        def text():
            size = log.seek(0, 2)
            log.seek(max(0, size - KEEP))
            return log.read().decode('utf-8', 'replace').replace('\x00', '')
        last = start
        while p.poll() is None:
            time.sleep(1)
            if time.time() - last > 120:
                row, last = (save(row, name, None, text()), time.time())
        code = p.returncode
        save(row, name, code, text())
        if emit:
            out.seek(0)
            sys.stdout.write(out.read().decode())
    took = datetime.timedelta(seconds=int(time.time() - start))
    print(f"{('ok' if code == 0 else 'failed')} · {took}", file=sys.stderr if emit else sys.stdout)
    sys.exit(code)
if __name__ == '__main__':
    main()
