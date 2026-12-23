import argparse
import json
import os
import sys
import psycopg2

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('archivo')
    ap.add_argument('--todos', action='store_true')
    ap.add_argument('--max', type=int, default=4)
    ap.add_argument('--ventana', type=int, default=6)
    ap.add_argument('--solo-nuevos', action='store_true')
    args = ap.parse_args()
    with open(args.archivo, encoding='utf-8') as f:
        candidatos = json.load(f)
    if not candidatos:
        sys.exit('El archivo de boletines está vacío')
    candidatos.sort(key=lambda b: int(b['numero']), reverse=True)
    dsn = os.environ.get('DATABASE_URL') or os.environ.get('DATABASE_PUBLIC_URL')
    if not dsn:
        sys.exit('Falta DATABASE_URL (o DATABASE_PUBLIC_URL)')
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT numero, estado FROM boletines')
            estados = dict(cur.fetchall())
    finally:
        conn.close()
    if args.todos:
        procesados = [int(n) for n, e in estados.items() if e == 'procesado' and str(n).isdigit()]
        piso = max(procesados) if procesados else -1
        pendientes = [c for c in candidatos[:args.ventana] if estados.get(c['numero'], 'no_existe') != 'procesado' and (not args.solo_nuevos or int(c['numero']) > piso)]
        pendientes = pendientes[:args.max]
        pendientes.sort(key=lambda b: int(b['numero']))
        print(f"{len(pendientes)} boletín(es) pendiente(s): {[c['numero'] for c in pendientes]}", file=sys.stderr)
        print(json.dumps(pendientes, ensure_ascii=False))
        return
    for candidato in candidatos:
        numero = candidato['numero']
        estado = estados.get(numero, 'no_existe')
        if estado != 'procesado':
            print(f'Elegido boletín {numero} (estado={estado}).', file=sys.stderr)
            print(json.dumps(candidato, ensure_ascii=False))
            return
    print(f'Los {len(candidatos)} boletines de la lista ya están todos importados -- no hay ninguno nuevo para procesar.', file=sys.stderr)
    print('NINGUNO')
if __name__ == '__main__':
    main()
