import argparse
import base64
import csv
import glob
import json
import os
import subprocess
import sys
import time
AQUI = os.path.dirname(os.path.abspath(__file__))
URL_PDF = 'https://portaltramites.inpi.gob.ar/Uploads/Boletines/{}_3_.pdf'

def correr(modulo, *args, salida=False):
    r = subprocess.run([sys.executable, os.path.join(AQUI, modulo + '.py'), *map(str, args)], stdout=subprocess.PIPE if salida else None, text=True)
    if r.returncode:
        sys.exit(r.returncode)
    return (r.stdout or '').strip()

def planificar(numero):
    ahora = int(time.time())
    if numero:
        lista = [{'numero': numero, 'fecha': None, 'pdf_url': URL_PDF.format(numero), 'comentario': 'forzado manualmente'}]
        limite = ahora + 240 * 60
    else:
        limite = ahora + 450 * 60
        os.makedirs('data', exist_ok=True)
        correr('batch_list', '--out', 'data/todos.json')
        lista = json.loads(correr('batch_plan', 'data/todos.json', '--todos', '--max', 4, salida=True))
    print(f"Boletines a procesar: {[b['numero'] for b in lista]}", file=sys.stderr)
    partes = [base64.b64encode(json.dumps({**b, 'indice': i, 'total': len(lista), 'limite': limite}).encode()).decode() for i, b in enumerate(lista)]
    print('list=' + json.dumps(partes))
    print('any=' + str(bool(partes)).lower())

def procesar(parte, solo_leer=False):
    it = json.loads(base64.b64decode(parte))
    os.makedirs('data', exist_ok=True)
    with open('data/boletines.json', 'w', encoding='utf-8') as f:
        json.dump([{k: it.get(k) for k in ('numero', 'fecha', 'pdf_url', 'comentario')}], f, ensure_ascii=False)
    correr('batch_text', '--urls-file', 'data/boletines.json', '--out-dir', 'data/textos')
    correr('batch_parse', '--text-dir', 'data/textos', '--out-dir', 'data/csv')
    archivos = sorted(glob.glob('data/csv/*.csv'))
    if not archivos:
        sys.exit('No hay CSVs para completar (revisar la extracción).')
    for f in archivos:
        numero = os.path.basename(f)[:-4]
        completo = f'data/csv/{numero}_completo.csv'
        if solo_leer:
            with open(f, encoding='utf-8') as g:
                filas = list(csv.DictReader(g))
            print(f'Prueba: {len(filas)} marcas leídas; columnas {(list(filas[0]) if filas else [])}. No se guarda nada.')
            continue
        correr('batch_fill', '--in', f, '--out', completo)
        restantes = max(1, it['total'] - it['indice'])
        minutos = max(15, min(300, int((it['limite'] - time.time()) / 60 / restantes - 8)))
        print(f'Tiempo para validar: {minutos} min', flush=True)
        correr('core', '--in', completo, '--out', f'data/csv/{numero}_completo_leads.csv', '--max-minutes', minutos)
        fecha = ['--fecha', it['fecha']] if it.get('fecha') and str(it['numero']) == numero else []
        correr('batch_load', '--in', f'data/csv/{numero}_completo_leads.csv', '--boletin', numero, *fecha)
if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--plan', action='store_true')
    ap.add_argument('--numero', default='')
    ap.add_argument('--parte')
    ap.add_argument('--solo-leer', default='false')
    a = ap.parse_args()
    if a.plan:
        planificar(a.numero.strip())
    else:
        procesar(a.parte, a.solo_leer == 'true')
