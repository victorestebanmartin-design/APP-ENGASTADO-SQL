"""Copia anonimizada de la planta en PythonAnywhere (PAW), para consultas y
demostraciones con datos reales sin tocar el servidor de planta.

**Emisor (el servidor de planta).** Un hilo de fondo, arrancado desde
``run_sql.py`` como la copia automática, hace cada ``ESPEJO_PAW_MINUTOS``
(15 por defecto; 0 = nunca) lo siguiente:

* saca una foto coherente de la BD (API de backup de SQLite, igual que
  ``backup_auto``) y la **anonimiza** en esa copia: cada operario pasa a
  llamarse por su número de empleado («Operario 25077»), en su ficha y en
  todas las copias de su nombre que guardan el report, ensayos, embalajes,
  propuestas… Se quitan además sus tarjetas y claves. Después ``VACUUM``,
  para que los nombres no sigan en las páginas libres del fichero;
* hace lo mismo con el avance de cada bono (``progreso_bono_*.json``, el
  report de trazabilidad);
* lo empaqueta con el mismo formato que «Exportar copia completa» (Excel de
  corte, documentos de máquinas, manguitos) y lo manda por HTTPS a PAW,
  solo si ha cambiado desde el último envío.

Igual que la copia al disco externo: sin internet, o con PAW caído, se apunta
el aviso (Admin → Datos y copias) y no pasa nada más. Nunca puede parar ni
ralentizar la planta. El servidor de planta nunca recibe: solo envía.

**Receptor (PAW).** ``/api/internal/espejo-recibir`` (``app/routes/sistema.py``)
solo acepta si la instalación tiene ``ESPEJO_RECEPTOR=1`` y el token de
despliegue. Sustituye sus datos con ``ConfigManager.importar_db``, que ya
valida, cambia la BD de forma segura y vuelve atrás si algo falla. Lo que se
haga en PAW se pierde en la siguiente copia: es para mirar, no para trabajar.
"""
import hashlib
import io
import json
import os
import sqlite3
import ssl
import tempfile
import threading
import time
import zipfile
from contextlib import closing
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.estado_json import cargar as _json_cargar, guardar as _json_guardar

FICHERO_ESTADO = 'espejo_paw_estado.json'   # en planta: cómo fue el último envío
FICHERO_META = 'espejo_paw_meta.json'       # en PAW: de cuándo es la copia
FICHERO_PROGRESO = 'espejo_paw_progreso.json'  # en planta: qué avance tiene ya PAW

# Columnas que guardan copiado el nombre de una persona. Lo que haya en ellas
# y no sea de un operario actual (uno dado de baja) se tapa igual.
COLUMNAS_NOMBRE = frozenset({
    'operario', 'operario_nombre', 'autor', 'autor_nombre', 'responsable_nombre',
    'revertida_por', 'restaurada_por_nombre', 'supervisor', 'creado_por',
    'updated_by', 'desactivado_por',
})
ALIAS_BAJA = 'Operario (baja)'
PREFIJO_ALIAS = 'Operario '

# Un nombre más corto que esto no se busca dentro de textos libres: taparía
# trozos de otras palabras. En las columnas de nombre se tapa igual.
_MIN_LARGO_BUSQUEDA = 4

_TIMEOUT_ENVIO_S = 180
# Pausa antes del primer envío: que el servidor se asiente al arrancar.
ESPERA_ARRANQUE_S = 180

# Una sola ronda a la vez, completa o de avance: así una copia completa
# preparada antes nunca llega después de un avance más nuevo y lo pisa.
_RONDA = threading.Lock()
_RECEPCION = threading.Lock()

# Resolver una propuesta en planta pide la copia completa ya (adelantar), sin
# esperar a los 15 minutos: si no, PAW la sigue enseñando pendiente. Se espera
# un poco antes de mandar para que varias seguidas vayan en una sola copia.
_PRISA = threading.Event()
ESPERA_ADELANTO_S = 20

# Avance ya mirado: {fichero: (mtime, tamaño)}. Solo se vuelve a leer el que
# cambia; la mayoría de las rondas no abren ningún fichero.
_VISTOS = {}
# Última ronda de avance sin nada que mandar (solo en memoria: escribir el
# estado cada minuto para decir «sin cambios» sería gastar disco por nada).
_ULTIMA_COMPROBACION = {}


# ── Configuración ───────────────────────────────────────────────────────────

def _minutos(app):
    try:
        return float(app.config.get('ESPEJO_PAW_MINUTOS', 15) or 0)
    except (TypeError, ValueError):
        return 15.0


def _segundos_progreso(app):
    """Cada cuánto se manda solo el avance de los bonos. 0 = solo con la
    copia completa."""
    try:
        return max(0.0, float(app.config.get('ESPEJO_PAW_PROGRESO_SEGUNDOS', 60) or 0))
    except (TypeError, ValueError):
        return 60.0


def _url_progreso(app):
    return (app.config.get('ESPEJO_PAW_URL') or '').replace('/espejo-recibir', '/espejo-progreso')


def _token():
    return os.environ.get('DEPLOY_SECRET', '').strip()


def motivo_desactivado(app):
    """Por qué este servidor no manda copia a PAW, o None si la manda."""
    if app.config.get('ESPEJO_RECEPTOR'):
        return 'Esta instalación es la copia de PythonAnywhere: recibe, no envía.'
    if app.config.get('MODO_DEMO'):
        return 'El modo práctica no manda copias.'
    if _minutos(app) <= 0:
        return 'Desactivada (ESPEJO_PAW_MINUTOS=0 en el .env).'
    if not app.config.get('ESPEJO_PAW_URL'):
        return 'Falta PA_DOMAIN (o ESPEJO_PAW_URL) en el .env del servidor.'
    if not _token():
        return 'Falta DEPLOY_SECRET en el .env del servidor.'
    return None


# ── Anonimizar ──────────────────────────────────────────────────────────────

def _alias_operarios(conn):
    """{nombre real: alias} con el número de empleado de cada operario.

    Sin número de empleado se usa el principio de su id, que no cambia entre
    copias: así un mismo operario se reconoce de una copia a la siguiente."""
    mapa, usados = {}, set()
    for oid, nombre, numero in conn.execute(
            'SELECT id, nombre, numero_empleado FROM operarios ORDER BY id'):
        numero = str(numero or '').strip()
        alias = f'{PREFIJO_ALIAS}{numero}' if numero else f'{PREFIJO_ALIAS}ID {str(oid)[:4]}'
        while alias in usados:
            alias = f'{alias}-{str(oid)[:4]}'
        usados.add(alias)
        if nombre:
            mapa[str(nombre)] = alias
    return mapa


def _reemplazos(mapa):
    """Pares (texto, alias) para buscar en texto libre, el más largo primero:
    «Ana Pérez» antes que «Ana». Cada nombre tal cual, en MAYÚSCULAS (un bono
    «ZEFIRO JAVIER») y, si es compuesto, cada palabra suelta de al menos
    ``_MIN_LARGO_BUSQUEDA`` letras (el nombre de pila en un texto libre)."""
    pares = {}
    for nombre, alias in mapa.items():
        nombre = nombre.strip()
        candidatos = [nombre]
        palabras = nombre.split()
        if len(palabras) > 1:
            candidatos += palabras
        for texto in candidatos:
            if len(texto) >= _MIN_LARGO_BUSQUEDA:
                pares.setdefault(texto, alias)
                pares.setdefault(texto.upper(), alias)
    return sorted(pares.items(), key=lambda par: -len(par[0]))


def _tapar_nombre(valor, mapa):
    """Lo que va en una columna de nombre: su alias, o el de baja si no es
    de un operario actual. Lo que ya es un alias o un administrador se deja."""
    if not isinstance(valor, str) or not valor.strip():
        return valor
    if valor in mapa:
        return mapa[valor]
    if valor.startswith(PREFIJO_ALIAS) or 'admin' in valor.lower():
        return valor
    return ALIAS_BAJA


def _tapar_texto(valor, reemplazos):
    for nombre, alias in reemplazos:
        if nombre in valor:
            valor = valor.replace(nombre, alias)
    return valor


def _es_admin(modulos_permitidos):
    """1 si el operario tiene el módulo Administración (JSON de la columna)."""
    try:
        lista = json.loads(modulos_permitidos) if modulos_permitidos else None
    except (TypeError, ValueError):
        return 0
    return int(isinstance(lista, list) and 'admin' in lista)


def anonimizar_db(ruta):
    """Anonimiza en el sitio la BD de ``ruta`` (¡una copia, nunca la de
    planta!). Devuelve el mapa {nombre: alias} para usarlo en los JSON."""
    with closing(sqlite3.connect(ruta)) as conn:
        conn.execute('PRAGMA journal_mode=DELETE')
        tablas = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        mapa = _alias_operarios(conn) if 'operarios' in tablas else {}
        reemplazos = _reemplazos(mapa)
        conn.create_function('tapar_nombre', 1, lambda v: _tapar_nombre(v, mapa),
                             deterministic=True)
        conn.create_function('es_admin', 1, _es_admin, deterministic=True)
        conn.create_function('tapar_texto', 1,
                             lambda v: _tapar_texto(v, reemplazos) if isinstance(v, str) else v,
                             deterministic=True)

        # Los triggers fuera mientras tanto, y luego otra vez tal cual: los de
        # ensayos_traccion (solo inserciones) impedirían tapar sus nombres, y
        # otros tocarían fechas updated_at. Esto es la copia, no la de planta.
        triggers = [(n, sql) for n, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND sql IS NOT NULL")]
        for nombre, _ in triggers:
            conn.execute('DROP TRIGGER "' + nombre.replace('"', '""') + '"')

        if 'operarios' in tablas:
            # {columna: (no admite NULL, valor por defecto)}
            cols = {r[1]: (r[3], r[4]) for r in conn.execute('PRAGMA table_info(operarios)')}
            sets = ['nombre = tapar_nombre(nombre)']
            for col in ('tag_uid', 'clave_personal_hash', 'clave_intentos', 'clave_bloqueada_hasta'):
                if col in cols:
                    no_nulo, defecto = cols[col]
                    valor = 'NULL' if not no_nulo else (defecto if defecto is not None else "''")
                    if col == 'clave_personal_hash':
                        # Solo los administradores conservan el hash de su
                        # contraseña: así entran en PAW como en planta y
                        # aprueban propuestas por el buzón (app/buzon_paw.py).
                        valor = f'CASE WHEN es_admin(modulos_permitidos) THEN {col} ELSE {valor} END'
                    sets.append(f'{col} = {valor}')
            conn.execute('UPDATE operarios SET ' + ', '.join(sets))
        if 'operario_tag_capturas' in tablas:
            # Tarjetas leídas a medio dar de alta: UIDs de personas.
            conn.execute('DELETE FROM operario_tag_capturas')

        for tabla in tablas:
            ident = '"' + tabla.replace('"', '""') + '"'
            for col in [r[1] for r in conn.execute(f'PRAGMA table_info({ident})')]:
                if tabla == 'operarios' and col == 'nombre':
                    continue
                c = '"' + col.replace('"', '""') + '"'
                if col in COLUMNAS_NOMBRE:
                    conn.execute(f'UPDATE {ident} SET {c} = tapar_nombre({c}) '
                                 f"WHERE typeof({c}) = 'text'")
                elif reemplazos:
                    conn.execute(f'UPDATE {ident} SET {c} = tapar_texto({c}) '
                                 f"WHERE typeof({c}) = 'text' AND tapar_texto({c}) <> {c}")
        for _, sql in triggers:
            conn.execute(sql)
        conn.commit()
        # Sin esto los nombres de antes seguirían en las páginas libres.
        conn.execute('VACUUM')
    return mapa


def anonimizar_json(obj, mapa, _reemp=None):
    """Copia de ``obj`` (avance de un bono) con los nombres tapados."""
    reemplazos = _reemp if _reemp is not None else _reemplazos(mapa)
    if isinstance(obj, dict):
        nuevo = {}
        for clave, valor in obj.items():
            clave2 = _tapar_texto(clave, reemplazos) if isinstance(clave, str) else clave
            if clave in COLUMNAS_NOMBRE and isinstance(valor, str):
                nuevo[clave2] = _tapar_nombre(valor, mapa)
            else:
                nuevo[clave2] = anonimizar_json(valor, mapa, reemplazos)
        return nuevo
    if isinstance(obj, list):
        return [anonimizar_json(v, mapa, reemplazos) for v in obj]
    if isinstance(obj, str):
        return _tapar_texto(obj, reemplazos)
    return obj


def _progreso_anonimizado(nombre, datos, mapa, reemplazos):
    """(nombre de fichero, bytes) del avance de un bono, ya anonimizado. El
    mismo para la copia completa y para la de solo avance: así sus huellas
    se pueden comparar."""
    # El progreso va por nombre de bono, y el bono también se tapa en la BD:
    # el fichero se renombra igual para que sigan casando.
    return (_tapar_texto(nombre, reemplazos),
            json.dumps(anonimizar_json(datos, mapa, reemplazos),
                       ensure_ascii=False, indent=1).encode('utf-8'))


def _es_progreso(nombre):
    return nombre.startswith('progreso_bono_') and nombre.endswith('.json') and '/' not in nombre


def _huella(contenido):
    return hashlib.sha256(contenido).hexdigest()


# ── Paquete ─────────────────────────────────────────────────────────────────

def preparar_paquete(data_dir):
    """ZIP (formato «copia completa» de ``ConfigManager``) con los datos de
    ``data_dir`` anonimizados. Devuelve ``(bytes, huella)``: la huella solo
    depende del contenido, para no mandar dos veces lo mismo."""
    from app.config_manager import ConfigManager, DB_FILE_NAME, EXCEL_EXTS

    entradas = {}
    with tempfile.TemporaryDirectory(prefix='cojosw_espejo_') as tmp:
        copia = os.path.join(tmp, DB_FILE_NAME)
        with closing(sqlite3.connect(os.path.join(data_dir, DB_FILE_NAME))) as src, \
                closing(sqlite3.connect(copia)) as dst:
            src.backup(dst)
        mapa = anonimizar_db(copia)
        with open(copia, 'rb') as f:
            entradas[DB_FILE_NAME] = f.read()

    cortes = os.path.join(data_dir, 'cortes')
    if os.path.isdir(cortes):
        for nombre in sorted(os.listdir(cortes)):
            ruta = os.path.join(cortes, nombre)
            if os.path.isfile(ruta) and nombre.lower().endswith(EXCEL_EXTS):
                with open(ruta, 'rb') as f:
                    entradas['cortes/' + nombre] = f.read()

    reemplazos = _reemplazos(mapa)
    cm = ConfigManager(None, os.path.dirname(data_dir))
    cm.data_dir = data_dir
    for nombre in cm._archivos_adicionales():
        ruta = os.path.join(data_dir, *nombre.split('/'))
        if nombre.endswith('.json'):
            with open(ruta, encoding='utf-8') as f:
                datos = json.load(f)
            nombre, contenido = _progreso_anonimizado(nombre, datos, mapa, reemplazos)
            entradas[nombre] = contenido
        else:
            with open(ruta, 'rb') as f:
                entradas[nombre] = f.read()

    huella = hashlib.sha256()
    for nombre in sorted(entradas):
        huella.update(nombre.encode('utf-8') + b'\0')
        huella.update(hashlib.sha256(entradas[nombre]).digest())

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for nombre in sorted(entradas):
            zf.writestr(nombre, entradas[nombre])
        zf.writestr('manifest.json', json.dumps(
            {'version': 1, 'tipo': 'completo', 'archivos': sorted(entradas)}, ensure_ascii=False))
    return buf.getvalue(), huella.hexdigest()


# ── Envío ───────────────────────────────────────────────────────────────────

def _contexto_ssl():
    """La red de la fábrica inspecciona el HTTPS con un certificado que Windows
    conoce y OpenSSL no (ver deploy.py): con truststore se usa el almacén de
    Windows, sin dejar de verificar. Sin truststore, el de siempre."""
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        return ssl.create_default_context()


def _enviar(url, contenido, fecha, version):
    """POST del paquete. Devuelve (ok, detalle)."""
    req = Request(url, data=contenido, method='POST', headers={
        'X-Deploy-Token': _token(),
        'Content-Type': 'application/zip',
        'X-Espejo-Fecha': fecha,
        'X-Espejo-Version': version,
    })
    try:
        with urlopen(req, timeout=_TIMEOUT_ENVIO_S, context=_contexto_ssl()) as resp:
            cuerpo = resp.read().decode('utf-8', 'replace')
    except HTTPError as e:
        cuerpo = e.read().decode('utf-8', 'replace')
        try:
            motivo = json.loads(cuerpo).get('message') or cuerpo[:200]
        except ValueError:
            motivo = cuerpo[:200]
        if e.code == 401:
            motivo = 'PythonAnywhere no acepta el token: DEPLOY_SECRET no coincide con el suyo.'
        return False, f'PythonAnywhere ha respondido {e.code}: {motivo}'
    except (URLError, OSError) as e:
        return False, f'No se llega a PythonAnywhere ({getattr(e, "reason", e)}). ¿Hay internet en el servidor?'
    try:
        datos = json.loads(cuerpo)
    except ValueError:
        return False, 'PythonAnywhere ha respondido algo que no se entiende: ' + cuerpo[:200]
    if not datos.get('success'):
        return False, datos.get('message') or 'PythonAnywhere no ha podido cargar la copia.'
    return True, datos.get('message') or 'Copia cargada en PythonAnywhere'


def _ahora():
    return datetime.now().isoformat(timespec='seconds')


def hacer_ronda(app, forzar=False):
    """Prepara y manda la copia si ha cambiado (o siempre, con ``forzar``).

    Devuelve el estado guardado, o None si ya había una ronda en marcha."""
    if not _RONDA.acquire(blocking=False):
        return None
    try:
        data_dir = app.config['DATA_DIR']
        ruta_estado = os.path.join(data_dir, FICHERO_ESTADO)
        estado = _json_cargar(ruta_estado, {})
        motivo = motivo_desactivado(app)
        if motivo:
            return estado
        fecha = _ahora()
        try:
            contenido, huella = preparar_paquete(data_dir)
        except Exception as e:
            app.logger.exception('Copia a PythonAnywhere: no se pudo preparar')
            estado.update(fecha=fecha, ok=False, detalle=f'No se pudo preparar la copia: {e}')
            _json_guardar(ruta_estado, estado)
            return estado

        if not forzar and estado.get('ok') and estado.get('huella') == huella:
            estado.update(fecha=fecha, detalle='Sin cambios desde el último envío')
            _json_guardar(ruta_estado, estado)
            return estado

        from app.version import actual as version_actual
        ok, detalle = _enviar(app.config['ESPEJO_PAW_URL'], contenido, fecha, version_actual())
        estado.update(fecha=fecha, ok=ok, detalle=detalle)
        if ok:
            estado.update(ultima_ok=fecha, huella=huella, kb=len(contenido) // 1024)
            app.logger.info('Copia a PythonAnywhere: enviada (%d KB)', len(contenido) // 1024)
            # PAW tiene ahora el avance de este paquete: lo que cambie a partir
            # de aquí lo manda la ronda de avance.
            _apuntar_progreso_de_paquete(data_dir, contenido)
        else:
            app.logger.warning('Copia a PythonAnywhere: %s', detalle)
        _json_guardar(ruta_estado, estado)
        return estado
    finally:
        _RONDA.release()


# ── Solo el avance de los bonos, más a menudo ───────────────────────────────

def _apuntar_progreso_de_paquete(data_dir, contenido):
    """Tras una copia completa buena: el avance que tiene PAW es el del paquete."""
    with zipfile.ZipFile(io.BytesIO(contenido)) as zf:
        enviados = {n: _huella(zf.read(n)) for n in zf.namelist() if _es_progreso(n)}
    ruta = os.path.join(data_dir, FICHERO_PROGRESO)
    estado = _json_cargar(ruta, {})
    estado['enviados'] = enviados
    _json_guardar(ruta, estado)
    _VISTOS.clear()


def _mapa_operarios(db_path):
    """{nombre: alias} leyendo la BD de planta en solo lectura."""
    from pathlib import Path
    with closing(sqlite3.connect(Path(db_path).as_uri() + '?mode=ro', uri=True, timeout=10)) as conn:
        return _alias_operarios(conn)


def _candados_por_fichero(db_path):
    """{fichero de progreso: candado de su bono}: el mismo candado con el que
    la app lee y escribe ese fichero. En Windows, tenerlo abierto justo cuando
    la app lo sustituye le haría reintentar el guardado."""
    try:
        from app.routes.progreso import _obtener_lock_progreso
        from pathlib import Path
        with closing(sqlite3.connect(Path(db_path).as_uri() + '?mode=ro', uri=True, timeout=10)) as conn:
            nombres = [r[0] for r in conn.execute('SELECT nombre FROM bonos') if r[0]]
    except Exception:
        return {}
    candados = {}
    for nombre in nombres:
        limpio = nombre.replace('/', '_').replace('\\', '_')
        candados[os.path.basename(f'progreso_bono_{limpio}.json')] = _obtener_lock_progreso(nombre)
    return candados


def _leer_cambiados(data_dir, db_path):
    """{fichero: (datos, (mtime, tamaño))} de los avances que han cambiado
    desde la última vez que se miraron."""
    try:
        nombres = [n for n in os.listdir(data_dir) if _es_progreso(n)]
    except OSError:
        return {}
    cambiados = {}
    candados = None
    for nombre in nombres:
        ruta = os.path.join(data_dir, nombre)
        try:
            st = os.stat(ruta)
        except OSError:
            continue
        firma = (st.st_mtime, st.st_size)
        if _VISTOS.get(nombre) == firma:
            continue
        if candados is None:
            candados = _candados_por_fichero(db_path)
        candado = candados.get(nombre)
        try:
            if candado:
                with candado:
                    with open(ruta, encoding='utf-8') as f:
                        datos = json.load(f)
            else:
                with open(ruta, encoding='utf-8') as f:
                    datos = json.load(f)
        except (OSError, ValueError):
            continue  # a medio escribir o cogido: en la ronda siguiente
        cambiados[nombre] = (datos, firma)
    return cambiados


def hacer_ronda_progreso(app):
    """Manda a PAW solo el avance de los bonos que ha cambiado.

    Devuelve el estado de la ronda, o None si había otra ronda en marcha."""
    if not _RONDA.acquire(blocking=False):
        return None
    try:
        if motivo_desactivado(app):
            return None
        data_dir = app.config['DATA_DIR']
        db_path = os.path.join(data_dir, 'engastado.db')
        ruta_estado = os.path.join(data_dir, FICHERO_PROGRESO)
        estado = _json_cargar(ruta_estado, {})
        enviados = estado.get('enviados') or {}
        fecha = _ahora()

        cambiados = _leer_cambiados(data_dir, db_path)
        nuevos, firmas = {}, {}
        if cambiados:
            mapa = _mapa_operarios(db_path)
            reemplazos = _reemplazos(mapa)
            for nombre, (datos, firma) in cambiados.items():
                destino, contenido = _progreso_anonimizado(nombre, datos, mapa, reemplazos)
                firmas[nombre] = firma
                if enviados.get(destino) != _huella(contenido):
                    nuevos[destino] = contenido
        if not nuevos:
            _VISTOS.update(firmas)
            _ULTIMA_COMPROBACION['fecha'] = fecha
            return {**estado, 'comprobado': fecha}

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
            for nombre in sorted(nuevos):
                zf.writestr(nombre, nuevos[nombre])
        from app.version import actual as version_actual
        ok, detalle = _enviar(_url_progreso(app), buf.getvalue(), fecha, version_actual())
        estado.update(fecha=fecha, ok=ok, detalle=detalle)
        if ok:
            # Solo se dan por vistos si han llegado: si no, se reintentan.
            _VISTOS.update(firmas)
            enviados.update({n: _huella(c) for n, c in nuevos.items()})
            estado.update(enviados=enviados, ultima_ok=fecha)
        else:
            app.logger.warning('Avance a PythonAnywhere: %s', detalle)
        _json_guardar(ruta_estado, estado)
        _ULTIMA_COMPROBACION['fecha'] = fecha
        return estado
    finally:
        _RONDA.release()


def resumen_estado(app):
    """Lo que enseña Admin → Datos y copias."""
    estado = _json_cargar(os.path.join(app.config['DATA_DIR'], FICHERO_ESTADO), {})
    estado.pop('huella', None)
    progreso = _json_cargar(os.path.join(app.config['DATA_DIR'], FICHERO_PROGRESO), {})
    progreso.pop('enviados', None)
    if _ULTIMA_COMPROBACION.get('fecha'):
        progreso['comprobado'] = _ULTIMA_COMPROBACION['fecha']
    url = app.config.get('ESPEJO_PAW_URL') or ''
    return {
        'activa': motivo_desactivado(app) is None,
        'motivo': motivo_desactivado(app),
        'cada_minutos': _minutos(app),
        'progreso_cada_segundos': _segundos_progreso(app),
        'web': url.split('/api/', 1)[0] if url else '',
        'ultimo': estado or None,
        'progreso': progreso or None,
    }


def _bucle(app):
    """Copia completa cada ``ESPEJO_PAW_MINUTOS`` y, entre medias, el avance
    cada ``ESPEJO_PAW_PROGRESO_SEGUNDOS``. Todo en este hilo y por turnos."""
    completa_s = max(60, int(_minutos(app) * 60))
    progreso_s = _segundos_progreso(app)
    paso_s = max(15, int(min(progreso_s, completa_s))) if progreso_s else completa_s
    time.sleep(ESPERA_ARRANQUE_S)
    ultima_completa = None
    while True:
        ahora = time.monotonic()
        try:
            if ultima_completa is None or ahora - ultima_completa >= completa_s:
                ultima_completa = ahora  # con fallo también: se reintenta a su hora
                hacer_ronda(app)
            elif progreso_s:
                hacer_ronda_progreso(app)
        except Exception:
            app.logger.exception('Copia a PythonAnywhere: fallo en esta ronda (se reintenta)')
        if _esperar_turno(paso_s):
            ultima_completa = None


def adelantar():
    """Pide la copia completa cuanto antes (tras ``ESPERA_ADELANTO_S``). Sin
    hilo de envío (PAW, tests, copia desactivada) no hace nada."""
    _PRISA.set()


def _esperar_turno(paso_s):
    """Espera a la ronda siguiente. True si alguien ha pedido adelantar."""
    if not _PRISA.wait(paso_s):
        return False
    time.sleep(ESPERA_ADELANTO_S)   # lo que se resuelva mientras va en la misma copia
    _PRISA.clear()
    return True


def arrancar(app):
    """Lanza el hilo de envío (daemon). Se llama una vez, desde run_sql.py."""
    motivo = motivo_desactivado(app)
    if motivo:
        app.logger.info('Copia a PythonAnywhere: no se envia. %s', motivo)
        return
    threading.Thread(target=_bucle, args=(app,), name='espejo-paw', daemon=True).start()
    app.logger.info('Copia a PythonAnywhere cada %s min, avance de bonos cada %s s -> %s',
                    app.config.get('ESPEJO_PAW_MINUTOS'), _segundos_progreso(app) or 'nunca',
                    app.config.get('ESPEJO_PAW_URL'))


# ── Recepción (solo en PAW) ─────────────────────────────────────────────────

def recibir(app, config_manager, contenido, fecha_origen='', version_origen=''):
    """Sustituye los datos de esta instalación por la copia recibida.

    Devuelve ``(ok, mensaje)``. Quien llama ya ha comprobado el token y que
    esta instalación es receptora."""
    if not _RECEPCION.acquire(blocking=False):
        return False, 'Ya se está cargando otra copia; esta se salta.'
    try:
        from app import _apply_migrations
        resultado = config_manager.importar_db(
            contenido, incluir_excels=True, guardar_respaldo=False,
            preparar_db=_apply_migrations)
        if not resultado.get('éxito'):
            return False, resultado.get('mensaje') or 'No se pudo cargar la copia'
        _volcar_wal(config_manager.db_path, app.logger)
        _json_guardar(os.path.join(app.config['DATA_DIR'], FICHERO_META), {
            'recibida': _ahora(),
            'generada': str(fecha_origen)[:19],
            'version_planta': str(version_origen)[:20],
        })
        return True, resultado.get('mensaje')
    finally:
        _RECEPCION.release()


_MAX_PROGRESO_BYTES = 20 * 1024 * 1024


def recibir_progreso(app, contenido, fecha_origen=''):
    """Escribe el avance de los bonos recibido. No toca la BD ni nada más.

    Devuelve ``(ok, mensaje)``. Quien llama ya ha comprobado el token y que
    esta instalación es receptora."""
    if not _RECEPCION.acquire(blocking=False):
        return False, 'Se está cargando una copia completa; el avance se reintenta.'
    try:
        from app.routes.progreso import _escribir_progreso_atomico
        data_dir = app.config['DATA_DIR']
        try:
            with zipfile.ZipFile(io.BytesIO(contenido)) as zf:
                infos = [i for i in zf.infolist() if not i.is_dir()]
                if sum(i.file_size for i in infos) > _MAX_PROGRESO_BYTES:
                    return False, 'El avance recibido es demasiado grande.'
                ficheros = {}
                for info in infos:
                    nombre = info.filename
                    if not _es_progreso(nombre) or '\\' in nombre \
                            or os.path.basename(nombre) != nombre:
                        return False, 'El avance recibido trae un fichero que no es de progreso.'
                    datos = json.loads(zf.read(info))
                    if not isinstance(datos, dict):
                        return False, 'El avance recibido no se entiende: ' + nombre
                    ficheros[nombre] = datos
        except (zipfile.BadZipFile, ValueError):
            return False, 'El avance recibido no se entiende.'
        for nombre, datos in ficheros.items():
            _escribir_progreso_atomico(os.path.join(data_dir, nombre), datos)
        ruta_meta = os.path.join(data_dir, FICHERO_META)
        meta = _json_cargar(ruta_meta, {})
        meta['progreso'] = str(fecha_origen)[:19] or _ahora()
        _json_guardar(ruta_meta, meta)
        return True, f'Avance de {len(ficheros)} bonos cargado'
    finally:
        _RECEPCION.release()


def _volcar_wal(db_path, logger):
    """Pasa al .db lo que la carga dejó en el -wal. Hasta entonces el .db
    suelto sigue teniendo las páginas de antes (los datos que había, nombres
    incluidos), y es lo que se lleva quien baje solo ese fichero."""
    try:
        with closing(sqlite3.connect(db_path, timeout=10)) as conn:
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    except sqlite3.Error:
        logger.warning('Copia de planta cargada, pero no se pudo volcar el WAL', exc_info=True)


def meta_recibida(app):
    """De cuándo es la copia que tiene esta instalación (PAW), o None."""
    if not app.config.get('ESPEJO_RECEPTOR'):
        return None
    return _json_cargar(os.path.join(app.config['DATA_DIR'], FICHERO_META), None) or None
