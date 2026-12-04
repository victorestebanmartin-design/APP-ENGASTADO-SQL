"""Modo práctica (demo): una copia de la planta para aprender y para enseñar.

Lo que se hace en la demo no toca la producción. Es la misma app, con la
misma pantalla y el mismo código, pero sobre una COPIA de los datos en
`data/demo/copia_<fecha>/`: base de datos, Excel de corte, progreso de los
bonos, configuración de lectores y gavetas…

Cómo se reparte el tráfico: en el mismo proceso y el mismo puerto conviven
dos apps Flask, la de verdad y la gemela (`create_app` con otra
configuración). `Despachador` mira la cookie `modo_demo` de cada petición:
con ella va a la gemela y sin ella a la de verdad. Así las rutas absolutas
de las pantallas (`fetch('/api/...')`) sirven tal cual, no hace falta abrir
otro puerto en el cortafuegos, y las placas ESP32 (que no llevan cookies)
siguen hablando siempre con la de verdad.

Qué hay que cuidar:

- **La copia es de todo, configuración incluida.** Por eso el operario
  practica en su puesto, con sus máquinas y sus terminales. Se rehace desde
  Admin («Reiniciar copia»): la anterior se aparta y se borra cuando se pueda.
- **Nada sale de la demo.** Apagar o actualizar el servidor, grabar placas,
  copias de seguridad e importar o exportar datos no se pueden en la gemela
  (`_BLOQUEADAS`), e imprimir lo corta `impresion_planchas`. Esas cosas
  actúan sobre el PC y la red de verdad, no sobre la copia.
- **La formación sí es de verdad**: `FORMACION_DB_PATH` apunta a la BD real
  (ver app/formacion.py).
- **Sin lector de verdad.** La tarjeta llega a la app de verdad, así que en la
  demo se simula (`simular_tarjeta`).
- La cookie caduca sola (`DURACION_COOKIE`): un navegador de puesto que se
  quede en práctica volvería a la producción sin que nadie se acuerde de salir.
"""
import json
import logging
import os
import shutil
import sqlite3
import threading
from datetime import datetime

from werkzeug.http import parse_cookie

from app.ficheros import reemplazar_con_reintento

COOKIE = 'modo_demo'
DURACION_COOKIE = 3 * 3600   # segundos
CARPETA = 'demo'
_FICHERO_ACTUAL = 'actual.json'

# Subcarpetas de data/ que se copian enteras (las que necesita la app para
# trabajar: las mismas que la copia automática, ver backup_auto._CARPETAS).
_CARPETAS = ('cortes', 'maquinas_pdf', 'manguitos')
# Ficheros sueltos de data/ que NO se copian. La impresora, para que en la
# demo no haya ninguna configurada (y nada salga por error).
_NO_COPIAR = {'impresora.json', 'server.pid', 'backup_auto_estado.json'}

# Rutas que en la demo no se pueden usar: actúan sobre el PC, la red o las
# placas de verdad, no sobre la copia.
_BLOQUEADAS = (
    '/api/actualizar_sistema', '/api/apagar_servidor', '/api/reiniciar_servidor',
    '/api/internal/', '/api/exportar/', '/api/importar/', '/api/backups',
    '/api/sistema/copia_auto', '/api/sistema/espejo_paw', '/api/hotspot/', '/api/pantalla_p4/grabar',
    '/api/esp32/flash_usb', '/api/esp32/rfid/flash_usb', '/api/esp32/grabar_micropython',
    '/api/esp32/drivers/', '/api/demo/reiniciar',
)

log = logging.getLogger(__name__)


def raiz(data_dir):
    return os.path.join(data_dir, CARPETA)


def esta_en_demo(environ):
    return parse_cookie(environ).get(COOKIE) == '1'


# ── La copia ────────────────────────────────────────────────────────────────

def _copiar_bd(origen, destino):
    """Copia consistente aunque la app esté escribiendo (API de backup de SQLite)."""
    src = sqlite3.connect(origen, timeout=30)
    dst = sqlite3.connect(destino)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()


def _dejar_sin_nadie_dentro(ruta_bd):
    """En la copia nadie está trabajando: si no, el operario que practica
    figuraría «ya dentro en otro puesto» y los paquetes saldrían bloqueados."""
    conn = sqlite3.connect(ruta_bd)
    try:
        for sql in ("UPDATE operario_logins SET activo = 0 WHERE activo = 1",
                    "DELETE FROM sesiones_trabajo",
                    "DELETE FROM operario_tag_capturas",
                    "DELETE FROM login_requests"):
            try:
                conn.execute(sql)
            except sqlite3.OperationalError:
                pass  # tabla o columna que esta instalación no tiene
        conn.commit()
    finally:
        conn.close()


def preparar_copia(config):
    """Hace una copia nueva de la planta. Devuelve su carpeta."""
    data_dir = config['DATA_DIR']
    nombre = 'copia_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    destino = os.path.join(raiz(data_dir), nombre)
    os.makedirs(destino)
    _copiar_bd(config['DB_PATH'], os.path.join(destino, 'engastado.db'))
    _dejar_sin_nadie_dentro(os.path.join(destino, 'engastado.db'))

    for fichero in os.listdir(data_dir):
        ruta = os.path.join(data_dir, fichero)
        if fichero.endswith('.json') and fichero not in _NO_COPIAR and os.path.isfile(ruta):
            shutil.copy2(ruta, os.path.join(destino, fichero))
    for sub in _CARPETAS:
        origen = os.path.join(data_dir, sub)
        if os.path.isdir(origen):
            shutil.copytree(origen, os.path.join(destino, sub))
        else:
            os.makedirs(os.path.join(destino, sub))

    tmp = os.path.join(raiz(data_dir), _FICHERO_ACTUAL + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'copia': nombre, 'fecha': datetime.now().isoformat(timespec='seconds')}, f)
    reemplazar_con_reintento(tmp, os.path.join(raiz(data_dir), _FICHERO_ACTUAL))
    return destino


def copia_actual(data_dir):
    """{'copia', 'fecha'} de la copia en uso, o None si no hay ninguna."""
    try:
        with open(os.path.join(raiz(data_dir), _FICHERO_ACTUAL), encoding='utf-8') as f:
            datos = json.load(f)
    except (OSError, ValueError):
        return None
    if not os.path.isfile(os.path.join(raiz(data_dir), datos.get('copia', ''), 'engastado.db')):
        return None
    return datos


def _borrar_copias_viejas(data_dir, actual):
    """Las copias apartadas se borran cuando se puede. En Windows una que aún
    tenga una petición en marcha no se deja: ya caerá en el siguiente reinicio."""
    base = raiz(data_dir)
    for nombre in os.listdir(base):
        if nombre.startswith('copia_') and nombre != actual:
            shutil.rmtree(os.path.join(base, nombre), ignore_errors=True)


# ── La app gemela ───────────────────────────────────────────────────────────

def _config_demo(config_real, carpeta):
    valores = {k: v for k, v in config_real.items() if k.isupper()}
    db_path = os.path.join(carpeta, 'engastado.db')
    valores.update({
        'MODO_DEMO': True,
        'DB_PATH': db_path,
        'SQLALCHEMY_DATABASE_URI': f'sqlite:///{db_path}',
        'DATA_DIR': carpeta,
        'UPLOAD_FOLDER': os.path.join(carpeta, 'cortes'),
        'MAQUINAS_PDF_FOLDER': os.path.join(carpeta, 'maquinas_pdf'),
        'PRINTER_SIMULATION_DIR': os.path.join(carpeta, 'etiquetas_simuladas'),
        # La formación que se haga practicando cuenta de verdad.
        'FORMACION_DB_PATH': config_real['DB_PATH'],
        'DATA_DIR_REAL': config_real['DATA_DIR'],
        # Sesión aparte: entrar o salir de la demo no mezcla operario ni Admin.
        'SESSION_COOKIE_NAME': 'session_demo',
    })

    def init_app(app):
        for clave in ('UPLOAD_FOLDER', 'MAQUINAS_PDF_FOLDER', 'PRINTER_SIMULATION_DIR'):
            os.makedirs(app.config[clave], exist_ok=True)

    valores['init_app'] = staticmethod(init_app)
    return type('ConfigDemo', (), valores)


def _instalar_bloqueos(app):
    from flask import jsonify, request

    @app.before_request
    def _solo_lo_que_no_sale_de_la_demo():
        if request.path.startswith(_BLOQUEADAS):
            return jsonify({
                'success': False,
                'message': 'En modo práctica no se puede: esto actúa sobre el servidor o las placas de verdad.',
                'error': 'En modo práctica no se puede: esto actúa sobre el servidor o las placas de verdad.',
                'consejo': 'Sal del modo práctica (botón de arriba) para hacerlo de verdad.',
            }), 403


class Gemelo:
    """La app de la demo, creada al primer uso y rehecha al reiniciar la copia."""

    def __init__(self, app_real):
        self.app_real = app_real
        self._candado = threading.Lock()
        self._app = None
        self._copia = None

    def _crear(self, carpeta):
        from app import create_app
        app = create_app(_config_demo(self.app_real.config, carpeta))
        _instalar_bloqueos(app)
        return app

    def obtener(self):
        """App gemela lista para atender. Hace la primera copia si no hay."""
        with self._candado:
            data_dir = self.app_real.config['DATA_DIR']
            actual = copia_actual(data_dir)
            if actual is None:
                preparar_copia(self.app_real.config)
                actual = copia_actual(data_dir)
            if self._app is None or self._copia != actual['copia']:
                anterior = self._app
                self._app = self._crear(os.path.join(raiz(data_dir), actual['copia']))
                self._copia = actual['copia']
                if anterior is not None:
                    anterior.extensions['db'].engine.dispose()
            return self._app

    def reiniciar(self):
        """Copia nueva de la planta: todo lo practicado hasta ahora se descarta."""
        with self._candado:
            preparar_copia(self.app_real.config)
        app = self.obtener()
        try:
            _borrar_copias_viejas(self.app_real.config['DATA_DIR'], self._copia)
        except OSError:
            log.exception('No se pudieron borrar las copias viejas de la demo')
        return app

    def cerrar(self):
        with self._candado:
            if self._app is not None:
                self._app.extensions['db'].engine.dispose()
                self._app = None


class Despachador:
    """Middleware WSGI: con la cookie de la demo, la petición va a la gemela."""

    def __init__(self, gemelo, wsgi_real):
        self.gemelo = gemelo
        self.wsgi_real = wsgi_real

    def __call__(self, environ, start_response):
        if esta_en_demo(environ):
            try:
                demo = self.gemelo.obtener()
            except Exception:
                # Sin copia no hay demo: mejor la app de verdad con su aviso
                # (la cabecera dice que NO estás en práctica) que un 500.
                log.exception('No se pudo preparar el modo practica')
            else:
                return demo.wsgi_app(environ, start_response)
        return self.wsgi_real(environ, start_response)


def instalar(app):
    """Engancha el modo demo a la app de verdad (lo llama create_app)."""
    if app.config.get('MODO_DEMO'):
        return
    gemelo = Gemelo(app)
    app.extensions['demo'] = gemelo
    app.wsgi_app = Despachador(gemelo, app.wsgi_app)
