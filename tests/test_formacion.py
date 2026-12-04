"""Registro de formación: tutorial terminado -> fila con nombre copiado e informe."""
import json
import sqlite3

from app import formacion


def _operario(app, op_id, nombre, modulos=None, activo=1):
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        conn.execute("INSERT INTO operarios (id, nombre, activo, modulos_permitidos) VALUES (?, ?, ?, ?)",
                     (op_id, nombre, activo, json.dumps(modulos) if modulos is not None else None))


def test_completar_por_login_queda_apuntado(client, app):
    _operario(app, 'op-a', 'Ana')
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        conn.execute("INSERT INTO operario_logins (id, operario_nombre, timestamp_login, ultimo_latido, activo) "
                     "VALUES ('lg-a', 'Ana', datetime('now'), datetime('now'), 1)")
    r = client.post('/api/formacion/completar', json={'tutorial': 'engastado', 'login_id': 'lg-a', 'puesto': 'P1'})
    assert r.status_code == 200, r.get_json()
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        fila = conn.execute("SELECT operario_id, operario_nombre, tutorial, tutorial_version, en_demo, puesto_nombre "
                            "FROM formacion_registros").fetchone()
    assert fila == ('op-a', 'Ana', 'engastado', formacion.TUTORIALES['engastado']['version'], 0, 'P1')


def test_sin_operario_o_tutorial_desconocido_400_con_consejo(client, app):
    r = client.post('/api/formacion/completar', json={'tutorial': 'engastado'})
    assert r.status_code == 400 and r.get_json()['consejo']
    _operario(app, 'op-a', 'Ana')
    assert client.post('/api/formacion/completar', json={'tutorial': 'nada', 'operario': 'Ana'}).status_code == 400
    _operario(app, 'op-b', 'Baja', activo=0)
    assert client.post('/api/formacion/completar', json={'tutorial': 'engastado', 'operario': 'Baja'}).status_code == 400


def test_informe_solo_para_admin_y_por_modulos(client, app, admin_client, monkeypatch):
    assert client.get('/api/admin/formacion').status_code == 401
    _operario(app, 'op-a', 'Ana')                        # sin restricción: le toca engastado
    _operario(app, 'op-m', 'Manu', modulos=['manguitos'])  # no usa engastado
    _operario(app, 'op-v', 'Vero')
    client.post('/api/formacion/completar', json={'tutorial': 'engastado', 'operario': 'Ana'})
    client.post('/api/formacion/completar', json={'tutorial': 'engastado', 'operario': 'Vero'})
    # El tutorial se rehace: Vero lo hizo con la versión de antes.
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        conn.execute("UPDATE formacion_registros SET tutorial_version = 0 WHERE operario_nombre = 'Vero'")

    datos = admin_client.get('/api/admin/formacion').get_json()
    estados = {op['nombre']: [c['estado'] for c in op['cursos']] for op in datos['operarios']}
    assert estados == {'Ana': ['al_dia'], 'Manu': [], 'Vero': ['version_anterior']}

    html = admin_client.get('/admin/formacion').get_data(as_text=True)
    assert 'Ana' in html and 'No usa este módulo' in html and 'Versión anterior' in html


def test_en_demo_se_guarda_en_la_bd_real(app, tmp_path):
    """La práctica es de mentira, la formación no: con FORMACION_DB_PATH va a la otra BD."""
    import shutil
    real = tmp_path / 'real.db'
    shutil.copy(app.config['DB_PATH'], real)
    with sqlite3.connect(real) as conn:
        conn.execute("INSERT INTO operarios (id, nombre) VALUES ('op-a', 'Ana')")
    app.config['FORMACION_DB_PATH'] = str(real)
    app.config['MODO_DEMO'] = True
    with app.app_context():
        registro, error = formacion.registrar('Ana', 'engastado')
    assert error is None and registro['en_demo'] == 1
    with sqlite3.connect(real) as conn:
        assert conn.execute("SELECT COUNT(*) FROM formacion_registros").fetchone() == (1,)
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        assert conn.execute("SELECT COUNT(*) FROM formacion_registros").fetchone() == (0,)


def test_el_tutorial_se_ofrece_en_su_pantalla_y_en_la_tarjeta_de_su_modulo(client, app):
    with app.test_request_context('/v3'):
        assert formacion.de_la_pagina('/v3') == ['engastado']
        assert formacion.de_la_pagina('/admin') == []
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        conn.execute("INSERT INTO puestos (id, nombre) VALUES ('p1', 'Puesto 1')")
    client.set_cookie('puesto_pc_id', 'p1')
    client.set_cookie('pc_modulo', 'engastado')
    html = client.get('/login').get_data(as_text=True)
    assert 'data-tutorial="engastado"' in html
    # Un PC de mangueras no ofrece el de engastado en su pantalla de tarjeta.
    client.set_cookie('pc_modulo', 'mangueras')
    html = client.get('/login').get_data(as_text=True)
    assert 'data-tutorial="engastado"' not in html and 'id="ayuda-btn"' in html
