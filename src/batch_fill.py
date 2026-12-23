import argparse
import csv
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import escape as xml_escape
SOAP_URL = 'https://ws.inpi.gob.ar/wsinpi.asmx'
SOAP_ACTION = 'http://tempuri.org/ConsultaCuitOTitular'
NS = {'a': 'http://tempuri.org/'}

def consultar_cuit(cuit: str, timeout: int=60, reintentos: int=2) -> list[dict]:
    return consultar_titular('', timeout=timeout, reintentos=reintentos, cuit=cuit)

def consultar_titular(titular: str, timeout: int=60, reintentos: int=2, cuit: str='') -> list[dict]:
    titular_safe = xml_escape(titular)
    body = f'<?xml version="1.0" encoding="utf-8"?>\n<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">\n  <soap:Body>\n    <ConsultaCuitOTitular xmlns="http://tempuri.org/">\n      <cuit>{xml_escape(cuit)}</cuit>\n      <titular>{titular_safe}</titular>\n    </ConsultaCuitOTitular>\n  </soap:Body>\n</soap:Envelope>'
    for intento in range(reintentos + 1):
        result = subprocess.run(['curl', '-sS', '-m', str(timeout), '-X', 'POST', SOAP_URL, '-H', 'Content-Type: text/xml; charset=utf-8', '-H', f'SOAPAction: "{SOAP_ACTION}"', '--data-binary', '@-'], input=body, capture_output=True, text=True)
        if result.returncode == 0 and result.stdout.strip():
            try:
                root = ET.fromstring(result.stdout)
            except ET.ParseError:
                if intento < reintentos:
                    time.sleep(5 * 2 ** intento)
                continue
            filas = []
            for grilla in root.iter('{http://tempuri.org/}GrillaMarcas'):
                fila = {child.tag.split('}')[-1]: child.text or '' for child in grilla}
                filas.append(fila)
            return filas
        if intento < reintentos:
            time.sleep(5 * 2 ** intento)
    return []

def completar(rows: list[dict], workers: int=8, delay: float=0.0) -> tuple[list[dict], list[str]]:
    objetivo = [r for r in rows if r['tipo'] in ('M', 'F')]
    titulares_unicos = sorted(set((r['titular'] for r in objetivo)))
    print(f'Marcas a completar: {len(objetivo)} | Titulares únicos a consultar: {len(titulares_unicos)}')
    cache: dict[str, dict] = {}
    fallidos = []
    completadas_count = 0
    if delay > 0:
        for titular in titulares_unicos:
            filas = consultar_titular(titular)
            if not filas:
                fallidos.append(titular)
            cache[titular] = {str(f.get('Acta', '')): f for f in filas}
            completadas_count += 1
            if completadas_count % 20 == 0 or completadas_count == len(titulares_unicos):
                print(f'  ...{completadas_count}/{len(titulares_unicos)} titulares consultados ({len(fallidos)} fallidos hasta ahora)')
            time.sleep(delay)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futuros = {ex.submit(consultar_titular, t, 30, 1): t for t in titulares_unicos}
            for fut in as_completed(futuros):
                titular = futuros[fut]
                try:
                    filas = fut.result()
                except Exception:
                    filas = []
                if not filas:
                    fallidos.append(titular)
                cache[titular] = {str(f.get('Acta', '')): f for f in filas}
                completadas_count += 1
                if completadas_count % 20 == 0 or completadas_count == len(titulares_unicos):
                    print(f'  ...{completadas_count}/{len(titulares_unicos)} titulares consultados ({len(fallidos)} fallidos hasta ahora)')
    completados = 0
    for r in rows:
        if r['tipo'] not in ('M', 'F'):
            r['denominacion_inpi'] = ''
            r['cuit'] = ''
            continue
        match = cache.get(r['titular'], {}).get(r['acta'])
        if match:
            r['denominacion_inpi'] = match.get('Denominacion', '')
            titulares_raw = match.get('Titulares', '')
            cuit_bruto = titulares_raw.strip().split()[0] if titulares_raw.strip() else ''
            r['cuit'] = cuit_bruto if re.match('^\\d{10,11}$', cuit_bruto) else ''
            if match.get('Denominacion'):
                completados += 1
        else:
            r['denominacion_inpi'] = ''
            r['cuit'] = ''
    print(f'\nCompletadas con éxito: {completados}/{len(objetivo)}')
    return (rows, fallidos)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--in', dest='in_path', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--workers', type=int, default=8)
    ap.add_argument('--delay', type=float, default=0.0)
    args = ap.parse_args()
    with open(args.in_path, encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    if not rows:
        sys.exit(f'{args.in_path} está vacío')
    rows, fallidos = completar(rows, workers=args.workers, delay=args.delay)
    if fallidos:
        print(f'Titulares sin respuesta del webservice: {len(fallidos)}')
    fieldnames = list(rows[0].keys())
    with open(args.out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
    print(f'\nGuardado: {args.out}')
if __name__ == '__main__':
    main()
