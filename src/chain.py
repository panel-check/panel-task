import sys
import notices
sys.exit(0 if notices.dejar('termino', {'tarea': sys.argv[1]}) else 1)
