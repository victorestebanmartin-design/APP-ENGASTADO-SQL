"""Modo práctica: una copia de la planta que no toca la producción (app/demo.py)."""
import json
import os
import sqlite3

import pytest

from app import demo


@pytest.fixture
def gemelo(app):
    yield app.extensions['demo']
    app.extensions['demo'].cerrar()


def _entrar(client):
    r = client.get('/demo/entrar?volver=/admin')
    assert r.status_code == 302 and r.headers['Location'].endswith('/admin')
    return r


def test_entrar_hace_la_copia_y_lo_de_dentro_no_toca_la_real(client, app, gemelo):
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        conn.execute("INSERT INTO operarios (id, nombre) VALUES ('op-a', 'Ana')")
        conn.execute("INSERT INTO operario_logins (id, operario_nombre, timestamp_login, ultimo_latido, activo) "
                     "VALUES ('lg-a', 'Ana', datetime('now'), datetime('now'), 1)")
    _entrar(client)
    copia = demo.copia_actual(app.config['DATA_DIR'])
    assert copia
    bd_demo = os.path.join(demo.raiz(app.config['DATA_DIR']), copia['copia'], 'engastado.db')
    with sqlite3.connect(bd_demo) as conn:
        # Copia de la planta, pero sin nadie trabajando.
        assert conn.execute("SELECT nombre FROM operarios").fetchall() == [('Ana',)]
        assert conn.execute("SELECT activo FROM operario_logins").fetchall() == [(0,)]

    assert client.get('/api/demo/estado').get_json()['en_demo'] is True
    # Lo que cambia en la copia no cambia en la real.
    with sqlite3.connect(bd_demo) as conn:
        conn.execute("UPDATE operarios SET nombre = 'Ana demo'")
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        assert conn.execute("SELECT nombre FROM operarios").fetchall() == [('Ana',)]

    # Al salir, la misma pantalla vuelve a la de verdad.
    r = client.get('/demo/salir?volver=/')
    assert r.status_code == 302
    assert client.get('/api/demo/estado').get_json()['en_demo'] is False


def test_la_peticion_va_a_la_bd_de_su_app(client, app, gemelo):
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        conn.execute("INSERT INTO operarios (id, nombre) VALUES ('op-a', 'Ana')")
    _entrar(client)
    copia = demo.copia_actual(app.config['DATA_DIR'])
    bd_demo = os.path.join(demo.raiz(app.config['DATA_DIR']), copia['copia'], 'engastado.db')
    with sqlite3.connect(bd_demo) as conn:
        conn.execute("INSERT INTO operarios (id, nombre) VALUES ('op-d', 'Solo en demo')")
    assert 'Solo en demo' in client.get('/api/demo/operarios').get_json()['operarios']
    client.get('/demo/salir')
    nombres = [o['nombre'] for o in client.get('/api/operarios').get_json()['operarios']]
    assert nombres == ['Ana']
    # Fuera de la demo no hay tarjeta simulada.
    assert client.get('/api/demo/operarios').status_code == 404


def test_en_demo_no_se_toca_el_servidor_ni_las_placas(client, app, gemelo, monkeypatch):
    _entrar(client)
    for ruta in ('/api/apagar_servidor', '/api/actualizar_sistema', '/api/esp32/flash_usb',
                 '/api/backups/restaurar', '/api/importar/db', '/api/demo/reiniciar'):
        r = client.post(ruta, json={})
        assert r.status_code == 403, ruta
        assert r.get_json()['consejo']


def test_en_demo_no_se_imprime(app, gemelo):
    from app import impresion_planchas
    demo_app = gemelo.obtener()
    with demo_app.app_context():
        with pytest.raises(impresion_planchas.ErrorImpresion, match='práctica'):
            impresion_planchas.imprimir_plancha('<p>x</p>', demo_app.config['DATA_DIR'])
    # La impresora no se copia: en la demo no hay ninguna configurada.
    assert not os.path.exists(os.path.join(demo_app.config['DATA_DIR'], 'impresora.json'))


def test_reiniciar_descarta_lo_practicado(client, app, admin_client, gemelo):
    _entrar(client)
    primera = demo.copia_actual(app.config['DATA_DIR'])['copia']
    assert client.post('/api/demo/reiniciar').status_code == 403   # desde dentro, no
    assert admin_client.post('/api/demo/reiniciar').status_code == 200
    segunda = demo.copia_actual(app.config['DATA_DIR'])['copia']
    assert segunda != primera
    assert not os.path.exists(os.path.join(demo.raiz(app.config['DATA_DIR']), primera))


def test_volver_solo_a_esta_app(client, gemelo):
    for malo in ('https://otra.web/', '//otra.web/x', 'javascript:alert(1)'):
        r = client.get('/demo/salir', query_string={'volver': malo})
        assert r.headers['Location'] in ('/', 'http://localhost/')


def test_tarjeta_simulada_entra_por_el_lector_del_puesto(client, app, gemelo):
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        conn.execute("INSERT INTO operarios (id, nombre, tag_uid) VALUES ('op-a', 'Ana', NULL)")
        conn.execute("INSERT INTO puestos (id, nombre) VALUES ('p1', 'Puesto 1')")
    client.set_cookie('puesto_pc_id', 'p1')
    client.set_cookie('pc_modulo', 'engastado')
    _entrar(client)
    r = client.post('/api/demo/tarjeta', json={'operario': 'Ana'})
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    assert d['operario_nombre'] == 'Ana' and d['puesto_id'] == 'p1'
    # El lector de mentira y la tarjeta de mentira quedan solo en la copia.
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        assert conn.execute("SELECT tag_uid FROM operarios").fetchone() == (None,)
        assert conn.execute("SELECT COUNT(*) FROM operario_logins").fetchone() == (0,)
    with open(os.path.join(gemelo.obtener().config['DATA_DIR'], 'esp32_rfid_devices.json'), encoding='utf-8') as f:
        assert any(d.get('puesto_id') == 'p1' for d in json.load(f).values())


def test_con_la_gemela_creada_la_real_sigue_devolviendo_sus_conexiones(app, gemelo):
    """El 2026-12-04 la real cerraba las sesiones de la gemela y no las suyas:
    en un minuto se quedó sin conexiones y se colgaron placas y puestos."""
    real = app.extensions['db']
    demo_app = gemelo.obtener()
    assert demo_app.extensions['db'] is not real
    assert str(demo_app.extensions['db'].engine.url) != str(real.engine.url)
    with app.app_context():
        real.session()                 # una sesión ORM coge conexión del pool
        assert real.session.registry.has()
    assert not real.session.registry.has()   # y al acabar la petición se suelta
    from repositories import db as global_db
    assert global_db is real


def test_desde_un_equipo_que_no_es_puesto_se_elige_de_cual_hacer(client, app, gemelo):
    """Desde el servidor el «lector» rechazaba a todos (Acceso denegado a Servidor)."""
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        conn.execute("INSERT INTO operarios (id, nombre) VALUES ('op-a', 'Ana')")
        conn.execute("INSERT INTO puestos (id, nombre) VALUES ('p1', 'Puesto 1')")
    _entrar(client)
    r = client.post('/api/demo/tarjeta', json={'operario': 'Ana'})
    assert r.status_code == 409 and r.get_json()['elegir_puesto']
    assert client.post('/api/demo/puesto', json={'puesto_id': 'nada'}).status_code == 404
    assert client.post('/api/demo/puesto', json={'puesto_id': 'p1'}).status_code == 200
    d = client.post('/api/demo/tarjeta', json={'operario': 'Ana'}).get_json()
    assert d['success'] and d['puesto_id'] == 'p1'
    # Fuera de la práctica ese puesto elegido no existe: el equipo sigue igual.
    client.get('/demo/salir')
    with app.test_request_context('/', headers={'Cookie': 'demo_puesto=p1'}):
        from app.routes.puestos import _pc_identidad
        assert _pc_identidad() == (None, None, None)
