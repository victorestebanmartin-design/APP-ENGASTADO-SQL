"""Copia anonimizada de planta en PythonAnywhere (app/espejo_paw.py).

Lo que no puede fallar: que salga un nombre, una tarjeta o una clave de
planta; que el servidor de planta se deje sustituir los datos; y que un
fallo al mandar la copia afecte a algo más que a su aviso en Admin.
"""
import io
import json
import os
import shutil
import sqlite3
import zipfile
from contextlib import closing

import pytest

from app import espejo_paw

TOKEN = 'token-de-prueba'
NOMBRE_LARGO = 'Ana María Pérez Gómez'
NOMBRE_CORTO = 'Rogelio'
NOMBRE_BAJA = 'Eustaquio Baja'


def _planta(app, tmp_path):
    """data/ de un servidor de planta, con operarios y su rastro por la BD
    y el avance de un bono."""
    data = tmp_path / 'planta' / 'data'
    (data / 'cortes').mkdir(parents=True)
    db = data / 'engastado.db'
    with closing(sqlite3.connect(app.config['DB_PATH'])) as src, closing(sqlite3.connect(db)) as dst:
        src.backup(dst)
    with closing(sqlite3.connect(db)) as c:
        c.execute("INSERT INTO operarios (id, nombre, numero_empleado, tag_uid, clave_personal_hash) "
                  "VALUES ('aaaa1111', ?, '25077', 'UID-SECRETO-1', 'hash-secreto')", (NOMBRE_LARGO,))
        c.execute("INSERT INTO operarios (id, nombre, tag_uid) VALUES ('bbbb2222', ?, 'UID-SECRETO-2')",
                  (NOMBRE_CORTO,))
        c.execute("INSERT INTO operario_logins (operario_nombre) VALUES (?)", (NOMBRE_LARGO,))
        c.execute("INSERT INTO operario_logins (operario_nombre) VALUES (?)", (NOMBRE_BAJA,))
        c.execute("INSERT INTO operario_tag_capturas (device_id, operario_id, token, expira_at, uid) "
                  "VALUES ('d1', 'aaaa1111', 't', '2099-01-01', 'UID-SECRETO-3')")
        # Registro de auditoría: sus triggers no dejan modificarlo en planta.
        c.execute("INSERT INTO ensayos_traccion (tipo, fecha, maquina_id, operario, comentario) "
                  "VALUES ('ensayo', '2026-12-01', 1, ?, ?)",
                  (NOMBRE_CORTO, f'Lo hizo {NOMBRE_LARGO} con prisa'))
        c.execute("INSERT INTO bonos (nombre) VALUES (?)", (f'ZEFIRO {NOMBRE_CORTO.upper()}',))
        c.commit()
    progreso = {'640204': {'operario': NOMBRE_CORTO,
                           'carros_registro': {'2': {'operario': NOMBRE_LARGO, 'fecha': 'x'}},
                           'nota': f'revisar con {NOMBRE_CORTO}'}}
    (data / f'progreso_bono_ZEFIRO {NOMBRE_CORTO.upper()}.json').write_text(
        json.dumps(progreso, ensure_ascii=False), encoding='utf-8')
    (data / 'cortes' / 'orden.xlsx').write_bytes(b'excel')
    return str(data)


def _todo_el_texto(paquete):
    """Cada fichero del ZIP en bruto, y su nombre, para buscar fugas."""
    with zipfile.ZipFile(io.BytesIO(paquete)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


# ── Anonimizar ──────────────────────────────────────────────────────────────

def test_no_sale_ningun_nombre_tarjeta_ni_clave(app, tmp_path):
    paquete, _ = espejo_paw.preparar_paquete(_planta(app, tmp_path))
    secretos = [NOMBRE_LARGO, NOMBRE_CORTO, NOMBRE_CORTO.upper(), NOMBRE_BAJA,
                'UID-SECRETO-1', 'UID-SECRETO-2', 'UID-SECRETO-3', 'hash-secreto']
    for nombre, contenido in _todo_el_texto(paquete).items():
        for secreto in secretos:
            assert secreto.encode('utf-8') not in contenido, (nombre, secreto)
            assert secreto not in nombre, nombre


def test_solo_los_administradores_conservan_el_hash_de_su_clave(app, tmp_path):
    """Para entrar en PAW con su usuario y aprobar propuestas (app/buzon_paw.py).
    El hash, nunca la clave; y la tarjeta tampoco."""
    data = _planta(app, tmp_path)
    with closing(sqlite3.connect(os.path.join(data, 'engastado.db'))) as c:
        c.execute("INSERT INTO operarios (id, nombre, tag_uid, clave_personal_hash, modulos_permitidos) "
                  "VALUES ('cccc3333', 'Jefa Planta', 'UID-JEFA', 'pbkdf2:hash-jefa', '[\"admin\"]')")
        c.commit()
    paquete, _ = espejo_paw.preparar_paquete(data)
    ruta = tmp_path / 'copia.db'
    ruta.write_bytes(_todo_el_texto(paquete)['engastado.db'])
    with closing(sqlite3.connect(ruta)) as c:
        claves = dict(c.execute('SELECT id, clave_personal_hash FROM operarios').fetchall())
        assert claves['cccc3333'] == 'pbkdf2:hash-jefa'
        assert claves['aaaa1111'] is None
        assert c.execute("SELECT tag_uid FROM operarios WHERE id='cccc3333'").fetchone() == (None,)


def test_los_operarios_quedan_con_su_numero(app, tmp_path):
    paquete, _ = espejo_paw.preparar_paquete(_planta(app, tmp_path))
    ruta = tmp_path / 'copia.db'
    ruta.write_bytes(_todo_el_texto(paquete)['engastado.db'])
    with closing(sqlite3.connect(ruta)) as c:
        ops = dict(c.execute('SELECT id, nombre FROM operarios WHERE id IN (?, ?)',
                             ('aaaa1111', 'bbbb2222')).fetchall())
        assert ops == {'aaaa1111': 'Operario 25077', 'bbbb2222': 'Operario ID bbbb'}
        logins = {r[0] for r in c.execute('SELECT operario_nombre FROM operario_logins')}
        assert {'Operario 25077', espejo_paw.ALIAS_BAJA} <= logins
        ensayo = c.execute('SELECT operario, comentario FROM ensayos_traccion').fetchone()
        assert ensayo == ('Operario ID bbbb', 'Lo hizo Operario 25077 con prisa')
        # Los triggers de auditoría siguen puestos en la copia.
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE ensayos_traccion SET operario = 'x'")
        assert c.execute('SELECT COUNT(*) FROM operario_tag_capturas').fetchone()[0] == 0
        assert c.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'


def test_el_progreso_se_tapa_y_sigue_casando_con_su_bono(app, tmp_path):
    paquete, _ = espejo_paw.preparar_paquete(_planta(app, tmp_path))
    ficheros = _todo_el_texto(paquete)
    ruta = tmp_path / 'copia.db'
    ruta.write_bytes(ficheros['engastado.db'])
    with closing(sqlite3.connect(ruta)) as c:
        bono = c.execute("SELECT nombre FROM bonos WHERE nombre LIKE 'ZEFIRO%'").fetchone()[0]
    progreso = json.loads(ficheros[f'progreso_bono_{bono}.json'])
    assert progreso['640204']['operario'] == 'Operario ID bbbb'
    assert progreso['640204']['carros_registro']['2']['operario'] == 'Operario 25077'
    assert progreso['640204']['nota'] == 'revisar con Operario ID bbbb'


def test_la_bd_de_planta_no_se_toca(app, tmp_path):
    data = _planta(app, tmp_path)
    antes = open(os.path.join(data, 'engastado.db'), 'rb').read()
    espejo_paw.preparar_paquete(data)
    assert open(os.path.join(data, 'engastado.db'), 'rb').read() == antes


def test_mismos_datos_misma_huella(app, tmp_path):
    data = _planta(app, tmp_path)
    assert espejo_paw.preparar_paquete(data)[1] == espejo_paw.preparar_paquete(data)[1]


# ── Recibir (PAW) ───────────────────────────────────────────────────────────

@pytest.fixture
def receptor(app, monkeypatch):
    monkeypatch.setenv('DEPLOY_SECRET', TOKEN)
    app.config['ESPEJO_RECEPTOR'] = True
    return app


def _post(client, paquete, token=TOKEN):
    return client.post('/api/internal/espejo-recibir', data=paquete,
                       headers={'X-Deploy-Token': token, 'Content-Type': 'application/zip',
                                'X-Espejo-Fecha': '2026-12-04T10:30:00', 'X-Espejo-Version': '1.50.0'})


def test_paw_carga_la_copia(receptor, client, tmp_path):
    paquete, _ = espejo_paw.preparar_paquete(_planta(receptor, tmp_path))
    r = _post(client, paquete)
    assert r.status_code == 200, r.get_json()
    data_dir = receptor.config['DATA_DIR']
    with closing(sqlite3.connect(os.path.join(data_dir, 'engastado.db'))) as c:
        assert c.execute("SELECT nombre FROM operarios WHERE id = 'aaaa1111'").fetchone() == ('Operario 25077',)
    # El .db suelto (lo que baja deploy.py --backup, sin su -wal) ya es la copia.
    solo_db = tmp_path / 'solo.db'
    shutil.copyfile(os.path.join(data_dir, 'engastado.db'), solo_db)
    with closing(sqlite3.connect(solo_db)) as c:
        assert c.execute("SELECT nombre FROM operarios WHERE id = 'aaaa1111'").fetchone() == ('Operario 25077',)
    assert os.path.exists(os.path.join(data_dir, 'cortes', 'orden.xlsx'))
    meta = espejo_paw.meta_recibida(receptor)
    assert meta['generada'] == '2026-12-04T10:30:00' and meta['version_planta'] == '1.50.0'
    # Sin dejar un respaldo de cada copia en el disco de PAW.
    assert not [n for n in os.listdir(data_dir) if n.startswith('engastado_backup_')]
    # Y cada pantalla avisa de que son datos copiados.
    assert 'Copia de planta anonimizada' in client.get('/login', follow_redirects=True).get_data(as_text=True)


def test_sin_token_no_carga(receptor, client, tmp_path):
    paquete, _ = espejo_paw.preparar_paquete(_planta(receptor, tmp_path))
    assert _post(client, paquete, token='otro').status_code == 401


def test_el_servidor_de_planta_no_se_deja_sustituir(app, client, tmp_path, monkeypatch):
    """Planta tiene el mismo token de despliegue: sin ESPEJO_RECEPTOR, nunca."""
    monkeypatch.setenv('DEPLOY_SECRET', TOKEN)
    app.config['ESPEJO_RECEPTOR'] = False
    paquete, _ = espejo_paw.preparar_paquete(_planta(app, tmp_path))
    assert _post(client, paquete).status_code == 403
    assert espejo_paw.meta_recibida(app) is None


def test_paquete_roto_no_toca_nada(receptor, client):
    r = _post(client, b'no es un zip')
    assert r.status_code == 422
    assert espejo_paw.meta_recibida(receptor) is None


# ── Enviar (planta) ─────────────────────────────────────────────────────────

@pytest.fixture
def emisor(app, tmp_path, monkeypatch):
    """App de planta cuyo data/ tiene la BD y lo demás (como en producción)."""
    monkeypatch.setenv('DEPLOY_SECRET', TOKEN)
    data = _planta(app, tmp_path)
    app.config.update(DATA_DIR=data, ESPEJO_PAW_URL='https://paw.example/api/internal/espejo-recibir',
                      ESPEJO_PAW_MINUTOS='15', ESPEJO_RECEPTOR=False)
    enviados, avances = [], []

    def _enviar(url, contenido, fecha, version):
        (avances if url.endswith('/espejo-progreso') else enviados).append(contenido)
        return True, 'ok'
    monkeypatch.setattr(espejo_paw, '_enviar', _enviar)
    app.enviados, app.avances = enviados, avances
    return app


@pytest.fixture(autouse=True)
def _sin_memoria_entre_tests():
    """Lo ya mirado vive en el módulo: cada test empieza de cero."""
    espejo_paw._VISTOS.clear()
    espejo_paw._ULTIMA_COMPROBACION.clear()
    yield
    espejo_paw._VISTOS.clear()


def test_solo_se_manda_si_ha_cambiado(emisor):
    assert espejo_paw.hacer_ronda(emisor)['ok']
    espejo_paw.hacer_ronda(emisor)
    assert len(emisor.enviados) == 1
    assert 'Sin cambios' in espejo_paw.resumen_estado(emisor)['ultimo']['detalle']
    espejo_paw.hacer_ronda(emisor, forzar=True)
    assert len(emisor.enviados) == 2


def test_un_fallo_al_mandar_solo_se_avisa(emisor, monkeypatch):
    espejo_paw.hacer_ronda(emisor)
    with closing(sqlite3.connect(os.path.join(emisor.config['DATA_DIR'], 'engastado.db'))) as c:
        c.execute("INSERT INTO bonos (nombre) VALUES ('otro')")
        c.commit()
    monkeypatch.setattr(espejo_paw, '_enviar', lambda *a: (False, 'No se llega a PythonAnywhere'))
    estado = espejo_paw.hacer_ronda(emisor)
    assert not estado['ok'] and estado['ultima_ok']
    # Tras un fallo se reintenta en la siguiente ronda aunque no cambie nada.
    monkeypatch.setattr(espejo_paw, '_enviar', lambda *a: (True, 'ok'))
    assert espejo_paw.hacer_ronda(emisor)['ok']


def test_adelantar_acorta_la_espera_una_vez(monkeypatch):
    import threading
    monkeypatch.setattr(espejo_paw, '_PRISA', threading.Event())
    monkeypatch.setattr(espejo_paw, 'ESPERA_ADELANTO_S', 0)
    assert espejo_paw._esperar_turno(0) is False     # nadie lo ha pedido: turno normal
    espejo_paw.adelantar()
    espejo_paw.adelantar()                           # dos seguidas, una sola copia
    assert espejo_paw._esperar_turno(0) is True
    assert espejo_paw._esperar_turno(0) is False


def test_sin_configurar_no_manda(emisor):
    for cambio, texto in (({'ESPEJO_PAW_MINUTOS': '0'}, 'ESPEJO_PAW_MINUTOS=0'),
                          ({'ESPEJO_PAW_URL': ''}, 'PA_DOMAIN'),
                          ({'ESPEJO_RECEPTOR': True}, 'recibe, no envía')):
        guardado = {k: emisor.config[k] for k in cambio}
        emisor.config.update(cambio)
        assert texto in espejo_paw.motivo_desactivado(emisor)
        espejo_paw.hacer_ronda(emisor, forzar=True)
        emisor.config.update(guardado)
    assert emisor.enviados == []


def test_admin_ve_el_estado_y_puede_mandar(emisor, admin_client, client):
    assert client.get('/api/sistema/espejo_paw').status_code in (302, 401, 403)
    d = admin_client.get('/api/sistema/espejo_paw').get_json()
    assert d['success'] and d['activa'] and d['web'] == 'https://paw.example'
    d = admin_client.post('/api/sistema/espejo_paw/ahora', json={}).get_json()
    assert d['success'] and d['ultimo']['ok'] and len(emisor.enviados) == 1


# ── Solo el avance de los bonos ─────────────────────────────────────────────

def _ficheros_de(paquete):
    with zipfile.ZipFile(io.BytesIO(paquete)) as zf:
        return {n: json.loads(zf.read(n)) for n in zf.namelist()}


def _progreso_de_planta(app):
    data = app.config['DATA_DIR']
    nombre = next(n for n in os.listdir(data) if n.startswith('progreso_bono_'))
    return os.path.join(data, nombre)


def _tocar_progreso(ruta, cambio):
    with open(ruta, encoding='utf-8') as f:
        datos = json.load(f)
    datos.update(cambio)
    with open(ruta, 'w', encoding='utf-8') as f:
        json.dump(datos, f, ensure_ascii=False)
    st = os.stat(ruta)
    os.utime(ruta, (st.st_atime, st.st_mtime + 5))  # que se note aunque sea el mismo segundo


def test_el_avance_solo_manda_lo_que_cambia_y_anonimizado(emisor):
    espejo_paw.hacer_ronda_progreso(emisor)
    assert len(emisor.avances) == 1
    (nombre, datos), = _ficheros_de(emisor.avances[0]).items()
    assert NOMBRE_CORTO.upper() not in nombre and NOMBRE_CORTO not in json.dumps(datos, ensure_ascii=False)
    assert datos['640204']['operario'] == 'Operario ID bbbb'

    espejo_paw.hacer_ronda_progreso(emisor)
    assert len(emisor.avances) == 1, 'sin cambios no se manda nada'

    _tocar_progreso(_progreso_de_planta(emisor), {'640999': {'operario': NOMBRE_LARGO}})
    espejo_paw.hacer_ronda_progreso(emisor)
    assert len(emisor.avances) == 2
    datos = next(iter(_ficheros_de(emisor.avances[1]).values()))
    assert datos['640999']['operario'] == 'Operario 25077'


def test_tras_la_copia_completa_el_avance_no_repite(emisor):
    espejo_paw.hacer_ronda(emisor)
    espejo_paw.hacer_ronda_progreso(emisor)
    assert emisor.avances == [], 'ese avance ya iba en la copia completa'


def test_un_avance_que_no_llega_se_reintenta(emisor, monkeypatch):
    monkeypatch.setattr(espejo_paw, '_enviar', lambda *a: (False, 'No se llega a PythonAnywhere'))
    estado = espejo_paw.hacer_ronda_progreso(emisor)
    assert estado['ok'] is False
    llegados = []
    monkeypatch.setattr(espejo_paw, '_enviar', lambda url, c, f, v: llegados.append(c) or (True, 'ok'))
    assert espejo_paw.hacer_ronda_progreso(emisor)['ok']
    assert len(llegados) == 1


def test_admin_ve_el_avance(emisor, admin_client):
    espejo_paw.hacer_ronda_progreso(emisor)
    d = admin_client.get('/api/sistema/espejo_paw').get_json()
    assert d['progreso_cada_segundos'] == 60 and d['progreso']['ok']
    assert 'enviados' not in d['progreso']


def _post_avance(client, ficheros, token=TOKEN):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for nombre, contenido in ficheros.items():
            zf.writestr(nombre, contenido)
    return client.post('/api/internal/espejo-progreso', data=buf.getvalue(),
                       headers={'X-Deploy-Token': token, 'Content-Type': 'application/zip',
                                'X-Espejo-Fecha': '2026-12-04T10:31:00'})


def test_paw_escribe_el_avance(receptor, client):
    r = _post_avance(client, {'progreso_bono_B1.json': json.dumps({'T1': {'operario': 'Operario 1'}})})
    assert r.status_code == 200, r.get_json()
    ruta = os.path.join(receptor.config['DATA_DIR'], 'progreso_bono_B1.json')
    with open(ruta, encoding='utf-8') as f:
        assert json.load(f)['T1']['operario'] == 'Operario 1'
    assert espejo_paw.meta_recibida(receptor)['progreso'] == '2026-12-04T10:31:00'


@pytest.mark.parametrize('nombre', ['engastado.db', '../progreso_bono_x.json',
                                    'cortes/progreso_bono_x.json', 'progreso_bono_x.txt'])
def test_paw_solo_acepta_ficheros_de_progreso(receptor, client, nombre):
    r = _post_avance(client, {nombre: '{}'})
    assert r.status_code == 422
    assert not os.path.exists(os.path.join(receptor.config['DATA_DIR'], 'engastado.db.nuevo'))


def test_el_avance_tampoco_entra_en_planta(app, client, monkeypatch):
    monkeypatch.setenv('DEPLOY_SECRET', TOKEN)
    app.config['ESPEJO_RECEPTOR'] = False
    assert _post_avance(client, {'progreso_bono_B1.json': '{}'}).status_code == 403
    assert _post_avance(client, {'progreso_bono_B1.json': '{}'}, token='otro').status_code == 401
    assert not os.path.exists(os.path.join(app.config['DATA_DIR'], 'progreso_bono_B1.json'))
