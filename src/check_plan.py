import argparse
import datetime as dt
import json
import os
import sys
import psycopg2
import psycopg2.extras
DIAS_PREVIOS = (7, 1, 2)

def _fecha_notificacion(fecha: dt.date) -> dt.date:
    cierre = fecha + dt.timedelta(days=30)
    return cierre + dt.timedelta(days=(2 - cierre.weekday()) % 7)

def elegir(conn, hoy: dt.date, maximo: int) -> list[str]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("\n            SELECT b.numero, b.fecha, b.oposiciones_buscadas_en\n            FROM boletines b\n            WHERE b.estado = 'procesado' AND b.fecha IS NOT NULL\n              AND EXISTS (SELECT 1 FROM marcas m WHERE m.boletin = b.numero AND m.es_lead = true)\n            ")
        filas = cur.fetchall()
    candidatos = []
    for f in filas:
        notif = _fecha_notificacion(f['fecha'])
        if hoy <= notif:
            cierre = f['fecha'] + dt.timedelta(days=30)
            candidatos.append({'numero': f['numero'], 'cierre': cierre, 'ultima_revision': f['oposiciones_buscadas_en'], 'notificacion': notif})
    _NUNCA = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    candidatos.sort(key=lambda c: (c['ultima_revision'] or _NUNCA, c['cierre']))
    if hoy.isoweekday() in DIAS_PREVIOS:
        miercoles = hoy + dt.timedelta(days=(2 - hoy.weekday()) % 7)
        urgentes = sorted((c for c in candidatos if c['notificacion'] == miercoles), key=lambda c: c['cierre'])
        if urgentes:
            print(f"Se notifican el miércoles {miercoles.isoformat()}: {', '.join((c['numero'] for c in urgentes))} (entran primero).", file=sys.stderr)
        candidatos = urgentes + [c for c in candidatos if c not in urgentes]
    print(f'Boletines en ventana de oposición: {len(candidatos)}. Elegidos esta corrida: {min(len(candidatos), maximo)}.', file=sys.stderr)
    return [c['numero'] for c in candidatos[:maximo]]

def main():
    ap = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--max', type=int, default=5)
    args = ap.parse_args()
    dsn = os.environ.get('DATABASE_URL') or os.environ.get('DATABASE_PUBLIC_URL')
    if not dsn:
        sys.exit('Falta DATABASE_URL (o DATABASE_PUBLIC_URL)')
    hoy = dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).date()
    conn = psycopg2.connect(dsn)
    try:
        elegidos = elegir(conn, hoy, args.max)
    finally:
        conn.close()
    print(json.dumps(elegidos))
if __name__ == '__main__':
    main()
