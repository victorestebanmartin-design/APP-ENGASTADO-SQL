"""
Script principal para ejecutar la aplicación SQL
Versión 2.0 - SQLite (sin permisos admin)
"""
# Lo PRIMERO, antes de cualquier print: run.bat manda la salida a un fichero
# de log y en Windows eso deja stdout en cp1252, donde no cabe un emoji.
from consola_utf8 import forzar_utf8
forzar_utf8()

# Un PC de oficina se suspende solo a los pocos minutos sin teclado ni raton,
# y suspendido no sirve nada: ni puestos ni placas. Ver mantener_despierto.py.
from mantener_despierto import mantener_despierto

import socket
import sys
import logging
from logging.handlers import RotatingFileHandler
import os
import sqlite3
from sqlite_setup import inicializar_sqlite

# Verificar dependencias
try:
    import sqlalchemy
    from flask import Flask
except ImportError as e:
    print("=" * 80)
    print("❌ ERROR: Faltan dependencias")
    print("=" * 80)
    print(f"Detalle: {e}")
    print("\nPor favor ejecuta:")
    print("  python -m pip install -r requirements.txt")
    print("=" * 80)
    sys.exit(1)

from config import Config


def init_sqlite_db_file():
    """Crear archivo de base de datos SQLite si no existe"""
    db_path = Config.DB_PATH
    
    if not os.path.exists(db_path):
        print(f"Base de datos no existe, creando: {db_path}")
        schema_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'schema_sqlite.sql')
        
        if os.path.exists(schema_path):
            try:
                inicializar_sqlite(db_path, schema_path)
                print(f"Base de datos creada: {db_path}")
            except Exception as e:
                print(f"Error creando base de datos: {e}")
                sys.exit(1)
        else:
            print(f"No se encontro schema_sqlite.sql")
            print("   Se creara la base de datos vacia")
    else:
        print(f"Usando base de datos existente: {db_path}")


def get_local_ip():
    """Obtiene la IP local de la máquina"""
    # 1er intento: resolver el hostname (funciona en redes aisladas sin internet)
    try:
        local_ip = socket.gethostbyname(socket.gethostname())
        if local_ip and not local_ip.startswith("127."):
            return local_ip
    except Exception:
        pass
    # 2o intento: deducir la IP por la ruta de salida (requiere red con gateway)
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        return local_ip
    except Exception:
        return "[IP no disponible]"


if __name__ == '__main__':
    # Verificar SQLite
    try:
        conn = sqlite3.connect(":memory:")
        sqlite_version = sqlite3.sqlite_version
        conn.close()
    except Exception:
        sqlite_version = "desconocida"
    
    print("=" * 80)
    print("SISTEMA DE ENGASTADO AUTOMATICO - SQLite V2.0")
    print("=" * 80)
    print(f"SQLite version: {sqlite_version}")
    print("NO requiere permisos de administrador")
    print("Soporta 4-10 usuarios concurrentes (WAL mode)")
    print("=" * 80)
    
    # Inicializar archivo de base de datos
    init_sqlite_db_file()
    
    # Crear aplicación Flask
    from app import create_app
    app = create_app(Config)
    
    # Configurar servidor
    local_ip = get_local_ip()
    port = int(os.environ.get('PORT', 5001))  # Puerto 5001 para distinguir del viejo
    
    print(f"\nServidor iniciado en:")
    print(f"   Local:      http://localhost:{port}")
    print(f"   Red local:  http://{local_ip}:{port}")
    # Antes de ponerse a servir, y desde el hilo principal (que es el que se
    # queda dentro de serve()): que el PC no se duerma dejando la nave sin app.
    despierto, detalle_reposo = mantener_despierto()

    # El icono (ARRANCAR.vbs -> run.bat) pide abrir la ventana de la app; un
    # `python run_sql.py` a mano, en desarrollo, no abre nada.
    import arranque_local
    abrir_ventana = os.environ.get('COJOSW_ABRIR_APP') == '1'
    url_local = f'http://localhost:{port}'

    # Si ya hay un servidor en marcha, no se arranca un segundo: se abre la app
    # contra el que ya esta sirviendo. Es lo que hace que darle otra vez al
    # icono sea inofensivo -- y evita que este proceso, que moriria enseguida al
    # no poder abrir el puerto, pise data/server.pid con un PID equivocado (que
    # es justo el que detener.bat usaria para parar el servidor bueno).
    if arranque_local.puerto_ocupado(port):
        print(f"Ya hay un servidor escuchando en el puerto {port}: no se arranca otro.")
        if abrir_ventana:
            arranque_local.abrir_app(url_local, Config.BASE_DIR)
        # Codigo 44: este arranque sobraba. Lo distingue run.bat para no
        # apuntarlo en el log como una caida ni dejar la consola en `pause`.
        sys.exit(44)

    if abrir_ventana:
        arranque_local.abrir_app_cuando_listo(port, url_local, Config.BASE_DIR)

    # PID en disco para poder pararlo desde fuera (detener.bat) cuando se
    # arranca sin ventana de consola. Ver servidor_pid.py.
    import atexit
    import servidor_pid
    servidor_pid.escribir(Config.DATA_DIR)
    atexit.register(servidor_pid.borrar, Config.DATA_DIR)

    # Copia de seguridad automatica en un hilo de fondo (solo en el proceso
    # local de planta; nunca en tests ni en wsgi.py).
    try:
        from app.backup_auto import arrancar as arrancar_backup
        arrancar_backup(app)
    except Exception as _e:
        print(f"Backup automatico no arrancado: {_e}")

    # Copia anonimizada a PythonAnywhere, para consultas (app/espejo_paw.py).
    try:
        from app.espejo_paw import arrancar as arrancar_espejo
        arrancar_espejo(app)
    except Exception as _e:
        print(f"Copia a PythonAnywhere no arrancada: {_e}")

    # Decisiones sobre propuestas tomadas en PythonAnywhere (app/buzon_paw.py).
    try:
        from app.buzon_paw import arrancar as arrancar_buzon
        arrancar_buzon(app)
    except Exception as _e:
        print(f"Buzon de PythonAnywhere no arrancado: {_e}")

    print(f"\nEntorno: {'development' if app.debug else 'production'}")
    print(f"Suspension del PC: {'evitada' if despierto else 'SIN evitar'} -> {detalle_reposo}")
    print(f"Base de datos: SQLite -> {Config.DB_PATH}")
    print("=" * 80)
    print("Para acceder desde otros dispositivos:")
    print(f"  1. Asegurate de estar en la misma red")
    print(f"  2. Abre un navegador y ve a: http://{local_ip}:{port}")
    print("=" * 80)
    print("\nPresiona Ctrl+C para detener el servidor")
    print("=" * 80)
    print()
    
    # Arrancar servidor
    # Nota: use_reloader=False (en el fallback) para que el watchdog de run.bat
    # controle el reinicio y el codigo de salida 42 (reinicio OTA) funcione.
    # El reinicio OTA usa os._exit(42) desde un hilo daemon (ver app/routes.py),
    # que termina el proceso entero desde cualquier thread, por lo que funciona
    # igual con el dev server de Flask que con el pool de threads de waitress.
    try:
        from waitress import serve
        # En planta hay ~8 pantallas de carro + ~10 lectores RFID sondeando en
        # bucle, mas 10 PCs con la web. threads=8 dejaba 8 huecos para ~40-50
        # peticiones/s: una sola atascada esperando el lock de SQLite se comia
        # 1/8 del servidor. Con el estado ya atomico (docs/plan-escalabilidad.md
        # fase 1) las peticiones son cortas; 24 hilos van sobrados y absorben
        # picos. channel_timeout bajo: una placa que se va (WiFi) deja el socket
        # colgado y hay que reciclarlo pronto.
        serve(app, host='0.0.0.0', port=port,
              threads=24, channel_timeout=60, connection_limit=300,
              ident='engastado')
    except ImportError:
        print("=" * 80)
        print("AVISO: waitress no esta instalado.")
        print("   Usando el servidor de DESARROLLO de Flask (NO apto para produccion).")
        print("   Instala waitress con: python -m pip install -r requirements.txt")
        print("=" * 80)
        try:
            app.run(
                host='0.0.0.0',
                port=port,
                debug=False,
                use_reloader=False
            )
        except SystemExit as e:
            sys.exit(e.code)
