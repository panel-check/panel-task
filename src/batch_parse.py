import argparse
import csv
import glob
import os
import re
import sys
PATTERN_SOLICITUD = re.compile('\\(21\\) Acta (?P<acta>\\d+) - \\(51\\) Clase\\s*\\n?\\s*(?P<clase>\\d+)\\s*\\n?\\(40\\)\\s*(?P<tipo>\\S+)\\s*\\(54\\)\\s*(?P<denominacion>.*?)\\s*\\(22\\)\\s*(?P<fecha>[\\d/]+\\s[\\d:.]+)\\s*-\\s*\\(73\\)\\s*\\n?(?P<titular>.*?)\\s*-\\s*(?P<pais>[A-Z]{2})\\s*\\*(?P<resto>.*?)(?=\\(21\\) Acta|\\Z)', re.S)
PATTERN_MATRICULA = re.compile('\\(74\\)\\s*(Part\\.|\\d+)')

def parse_boletin(text: str, numero_boletin: str) -> list[dict]:
    records = []
    for m in PATTERN_SOLICITUD.finditer(text):
        d = {k: m.group(k) for k in ['acta', 'clase', 'tipo', 'denominacion', 'fecha', 'titular', 'pais']}
        for k in d:
            d[k] = re.sub('\\s+', ' ', d[k]).strip()
        resto = m.group('resto')
        am = PATTERN_MATRICULA.search(resto)
        d['matricula_agente'] = am.group(1).strip() if am else ''
        d['boletin'] = numero_boletin
        d['link'] = f"https://portaltramites.inpi.gob.ar/MarcasConsultas/Resultado?acta={d['acta']}"
        records.append(d)
    return records
FIELDNAMES = ['boletin', 'acta', 'clase', 'tipo', 'denominacion', 'fecha', 'titular', 'pais', 'matricula_agente', 'link']

def _guardar_csv(records: list[dict], out_path: str):
    with open(out_path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=FIELDNAMES)
        w.writeheader()
        w.writerows(records)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--numero')
    ap.add_argument('--in', dest='in_path')
    ap.add_argument('--out')
    ap.add_argument('--text-dir')
    ap.add_argument('--out-dir')
    ap.add_argument('--merged-out')
    args = ap.parse_args()
    if args.in_path:
        if not args.numero or not args.out:
            sys.exit('--in requiere --numero y --out')
        text = open(args.in_path, encoding='utf-8').read()
        recs = parse_boletin(text, args.numero)
        _guardar_csv(recs, args.out)
        tipos = {}
        for r in recs:
            tipos[r['tipo']] = tipos.get(r['tipo'], 0) + 1
        print(f'Boletín {args.numero}: {len(recs)} marcas. Por tipo: {tipos}')
        return
    if args.text_dir:
        os.makedirs(args.out_dir or '.', exist_ok=True)
        todos = []
        for path in sorted(glob.glob(os.path.join(args.text_dir, '*_text.txt'))):
            numero = os.path.basename(path).split('_text.txt')[0]
            text = open(path, encoding='utf-8').read()
            recs = parse_boletin(text, numero)
            print(f'Boletín {numero}: {len(recs)} marcas')
            out_path = os.path.join(args.out_dir or '.', f'{numero}.csv')
            _guardar_csv(recs, out_path)
            todos.extend(recs)
        print(f"\nTotal: {len(todos)} marcas en {len(glob.glob(os.path.join(args.text_dir, '*_text.txt')))} boletines")
        if args.merged_out:
            _guardar_csv(todos, args.merged_out)
            print(f'Guardado consolidado: {args.merged_out}')
        return
    sys.exit('Usar --in (un boletín) o --text-dir (varios)')
if __name__ == '__main__':
    main()
