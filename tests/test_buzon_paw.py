"""Buzón de PythonAnywhere: aprobar propuestas de engastado en PAW y que se
apliquen en planta (app/buzon_paw.py)."""
from openpyxl import load_workbook
from sqlalchemy import text

from app import buzon_paw
from tests.test_engastado_propuestas import avisar, preparar

TOKEN = 'secreto-de-prueba'


def con_numero(app, operario_id, numero):
    from app.routes.base import db
    with db.engine.begin() as conn:
        conn.execute(text('UPDATE operarios SET numero_empleado=:n WHERE id=:id'),
                     {'n': numero, 'id': operario_id})


def montar(app, admin_client):
    ruta, operario, jefe = preparar(app, admin_client)
    con_numero(app, 'jefe', '1234')
    con_numero(app, 'autor', '9999')
    identificador = avisar(operario, [{'fila': 2, 'lado': 'de'}]).get_json()['id']
    return ruta, identificador


def resolver(cliente, identificador, **datos):
    return cliente.post(f'/api/engastado/propuestas/{identificador}/resolver', json=datos)


# ── En PAW ──────────────────────────────────────────────────────────────────

def test_en_paw_la_decision_va_al_buzon_y_no_toca_el_excel(app, admin_client):
    ruta, identificador = montar(app, admin_client)
    app.config['ESPEJO_RECEPTOR'] = True
    original = ruta.read_bytes()

    datos = admin_client.get('/api/engastado/propuestas').get_json()
    assert datos['remoto'] and datos['aprobar']

    assert resolver(admin_client, identificador, accion='aprobar').status_code == 400
    assert resolver(admin_client, identificador, accion='aprobar', numero_empleado='9999').status_code == 403
    assert resolver(admin_client, identificador, accion='aprobar', numero_empleado='5555').status_code == 403
    respuesta = resolver(admin_client, identificador, accion='aprobar', numero_empleado='1234', motivo='Visto')
    assert respuesta.status_code == 202, respuesta.get_json()
    assert resolver(admin_client, identificador, accion='rechazar', numero_empleado='1234').status_code == 409

    assert ruta.read_bytes() == original
    propuesta = admin_client.get('/api/engastado/propuestas').get_json()['propuestas'][0]
    assert propuesta['estado'] == 'pendiente'
    assert propuesta['buzon']['estado'] == 'pendiente'
    assert propuesta['buzon']['numero_empleado'] == '1234'


def test_en_paw_sin_pin_no_se_encola(app, admin_client, client):
    _, identificador = montar(app, admin_client)
    app.config['ESPEJO_RECEPTOR'] = True
    assert resolver(client, identificador, accion='aprobar', numero_empleado='1234').status_code == 401
    assert not buzon_paw.pendientes_para_planta(app)


def test_en_paw_no_se_revierte(app, admin_client):
    _, identificador = montar(app, admin_client)
    app.config['ESPEJO_RECEPTOR'] = True
    respuesta = admin_client.post(f'/api/engastado/propuestas/{identificador}/revertir', json={})
    assert respuesta.status_code == 409


def test_endpoints_internos_piden_token_y_ser_la_copia(app, admin_client, monkeypatch):
    _, identificador = montar(app, admin_client)
    monkeypatch.setenv('DEPLOY_SECRET', TOKEN)
    cabecera = {'X-Deploy-Token': TOKEN}
    cliente = app.test_client()

    assert cliente.get('/api/internal/buzon-paw').status_code == 401
    assert cliente.get('/api/internal/buzon-paw', headers=cabecera).status_code == 403   # planta

    app.config['ESPEJO_RECEPTOR'] = True
    resolver(admin_client, identificador, accion='rechazar', numero_empleado='1234')
    decisiones = cliente.get('/api/internal/buzon-paw', headers=cabecera).get_json()['decisiones']
    assert [(d['propuesta_id'], d['accion']) for d in decisiones] == [(identificador, 'rechazar')]

    respuesta = cliente.post('/api/internal/buzon-paw/resultado', headers=cabecera,
                             json={'id': decisiones[0]['id'], 'estado': 'aplicada', 'mensaje': 'ok'})
    assert respuesta.status_code == 200
    assert cliente.get('/api/internal/buzon-paw', headers=cabecera).get_json()['decisiones'] == []
    assert cliente.post('/api/internal/buzon-paw/resultado', headers=cabecera,
                        json={'id': 'no-existe', 'estado': 'aplicada'}).status_code == 404


# ── En planta ───────────────────────────────────────────────────────────────

def decision(identificador, accion='aprobar', numero='1234', id_='d1', motivo='Visto en plano'):
    return {'id': id_, 'tipo': 'engastado', 'propuesta_id': identificador, 'accion': accion,
            'motivo': motivo, 'numero_empleado': numero}


def test_planta_aplica_la_decision_una_sola_vez(app, admin_client):
    ruta, identificador = montar(app, admin_client)
    with app.app_context():
        estado, mensaje = buzon_paw.aplicar_decision(app, decision(identificador))
    assert estado == 'aplicada', mensaje
    assert load_workbook(ruta)['Format']['D2'].value == 'X1*'
    propuesta = admin_client.get('/api/engastado/propuestas').get_json()['propuestas'][0]
    assert propuesta['estado'] == 'aprobada'
    assert propuesta['responsable_nombre'] == 'Jefe'
    assert propuesta['motivo_resolucion'] == 'Desde PythonAnywhere: Visto en plano'

    # Si la respuesta a PAW se perdió, al repetirla no se aplica otra vez
    with app.app_context():
        assert buzon_paw.aplicar_decision(app, decision(identificador)) == (estado, mensaje)


def test_planta_rechaza_si_no_es_administrador(app, admin_client):
    ruta, identificador = montar(app, admin_client)
    original = ruta.read_bytes()
    with app.app_context():
        estado, mensaje = buzon_paw.aplicar_decision(app, decision(identificador, numero='9999'))
        assert estado == 'fallida' and 'no es administrador' in mensaje
        estado, mensaje = buzon_paw.aplicar_decision(app, decision(identificador, numero='5555', id_='d2'))
        assert estado == 'fallida'
    assert ruta.read_bytes() == original
    assert admin_client.get('/api/engastado/propuestas').get_json()['propuestas'][0]['estado'] == 'pendiente'


def test_planta_no_resuelve_dos_veces(app, admin_client):
    _, identificador = montar(app, admin_client)
    with app.app_context():
        assert buzon_paw.aplicar_decision(app, decision(identificador, accion='rechazar'))[0] == 'aplicada'
        estado, mensaje = buzon_paw.aplicar_decision(app, decision(identificador, id_='d2'))
    assert estado == 'fallida' and 'ya fue resuelta' in mensaje


def test_ronda_recoge_aplica_contesta_y_adelanta_la_copia(app, admin_client, monkeypatch):
    _, identificador = montar(app, admin_client)
    contestadas, copias = [], []

    def falsa_peticion(_app, ruta, cuerpo=None):
        if cuerpo is None:
            return {'success': True, 'decisiones': [decision(identificador)]}
        contestadas.append(cuerpo)
        return {'success': True}

    monkeypatch.setattr(buzon_paw, '_peticion', falsa_peticion)
    from app import espejo_paw
    monkeypatch.setattr(espejo_paw, 'hacer_ronda', lambda a, forzar=False: copias.append(1))

    estado = buzon_paw.hacer_ronda(app)
    assert estado['ok'] and estado['aplicadas'] == 1
    assert [(c['id'], c['estado']) for c in contestadas] == [('d1', 'aplicada')]
    assert copias == [1]


def test_ronda_sin_internet_no_revienta(app, monkeypatch):
    def sin_red(*_a, **_k):
        raise OSError('sin red')
    monkeypatch.setattr(buzon_paw, '_peticion', sin_red)
    estado = buzon_paw.hacer_ronda(app)
    assert estado['ok'] is False and 'No se llega' in estado['detalle']
