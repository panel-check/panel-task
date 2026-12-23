import atexit
import os
import sys
import time
import requests
import notices
ESPERAS_BLOQUEO = (5, 10, 20, 40, 80)
_dormir = time.sleep
BLOQUEOS_SEGUIDOS = 5
MIN_BLOQUEOS_SIN_OK = 3
MIN_BLOQUEOS_PORCENTAJE = 10
PORCENTAJE = 0.25
_estado = {'ok': 0, 'bloqueadas': 0, 'seguidas': 0, 'max_seguidas': 0, 'instalado': False}

def es_bloqueo(r: requests.Response) -> bool:
    if r.status_code in (403, 429, 503):
        return True
    ctype = r.headers.get('Content-Type', '').lower()
    if 'pdf' in ctype or 'octet-stream' in ctype:
        return False
    try:
        texto = r.text
    except Exception:
        return False
    return 'Web Page Blocked' in texto or 'Attack ID' in texto

def _hook(r: requests.Response, *args, **kwargs):
    if 'inpi.gob.ar' not in (r.url or ''):
        return r
    if es_bloqueo(r):
        _estado['bloqueadas'] += 1
        _estado['seguidas'] += 1
        _estado['max_seguidas'] = max(_estado['max_seguidas'], _estado['seguidas'])
        espera = ESPERAS_BLOQUEO[min(_estado['seguidas'], len(ESPERAS_BLOQUEO)) - 1]
        print(f"  INPI bloqueó la consulta ({_estado['seguidas']} seguida(s)): espero {espera} s", file=sys.stderr, flush=True)
        _dormir(espera)
    else:
        _estado['ok'] += 1
        _estado['seguidas'] = 0
    return r

def debe_cortar() -> bool:
    if _estado['seguidas'] >= BLOQUEOS_SEGUIDOS:
        if not _estado.get('aviso_corte'):
            _estado['aviso_corte'] = True
            print(f"::warning::INPI bloqueó {_estado['seguidas']} consultas seguidas: se corta la corrida (lo ya procesado queda guardado; el resto se retoma en la próxima corrida).", flush=True)
        return True
    return False

def instalar(s: requests.Session) -> None:
    s.hooks.setdefault('response', []).append(_hook)
    if not _estado['instalado']:
        _estado['instalado'] = True
        atexit.register(_al_terminar)

def motivo_masivo() -> str | None:
    ok, bl, seg = (_estado['ok'], _estado['bloqueadas'], _estado['max_seguidas'])
    total = ok + bl
    if seg >= BLOQUEOS_SEGUIDOS:
        return f'{seg} consultas seguidas bloqueadas'
    if bl >= MIN_BLOQUEOS_SIN_OK and ok == 0:
        return f'{bl} consultas bloqueadas y ninguna respondió bien'
    if bl >= MIN_BLOQUEOS_PORCENTAJE and total and (bl / total >= PORCENTAJE):
        return f'{bl} de {total} consultas bloqueadas ({bl / total:.0%})'
    return None

def _avisar(proceso: str, motivo: str) -> None:
    notices.dejar('bloqueo', {'proceso': proceso, 'motivo': motivo, 'ok': _estado['ok'], 'bloqueadas': _estado['bloqueadas']})

def enviar_prueba() -> None:
    _estado.update(ok=0, bloqueadas=7, seguidas=7, max_seguidas=7)
    _avisar('PRUEBA - Escanear actas nuevas', 'PRUEBA: 7 consultas seguidas bloqueadas')

def _al_terminar() -> None:
    ok, bl = (_estado['ok'], _estado['bloqueadas'])
    if bl:
        print(f"Monitor INPI: {ok} consultas OK, {bl} bloqueadas (máx. {_estado['max_seguidas']} seguidas)")
    motivo = motivo_masivo()
    if not motivo:
        return
    proceso = os.environ.get('GITHUB_WORKFLOW') or os.path.basename(sys.argv[0])
    print(f"::error::BLOQUEO MASIVO DE INPI en '{proceso}': {motivo}")
    _avisar(proceso, motivo)
    sys.stdout.flush()
    os._exit(3)
if __name__ == '__main__' and '--prueba' in sys.argv:
    enviar_prueba()
