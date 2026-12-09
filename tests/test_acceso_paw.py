"""Web privada en PythonAnywhere (app/acceso_paw.py): sin acceso solo se ve la
Visualización; el acceso se pide o se da con código, y caduca."""
from datetime import datetime, timedelta

import pytest

from app import acceso_paw, buzon_paw

TOKEN = 'secreto-de-prueba'


@pytest.fixture
def paw(app):
    app.config['ESPEJO_RECEPTOR'] = True
    acceso_paw._INTENTOS.clear()
    return app


def pedir(cliente, nombre='Laura', motivo='Revisar avance'):
    return cliente.post('/api/acceso-paw/publico/solicitar', json={'nombre': nombre, 'motivo': motivo})


def admin(cliente, **cuerpo):
    return cliente.post('/api/acceso-paw/admin', json=cuerpo)


def test_en_planta_no_cambia_nada(app, client):
    assert client.get('/manual').status_code == 200
    assert client.get('/acceso').status_code == 302
    assert client.post('/api/acceso-paw/publico/solicitar', json={}).status_code == 404


def test_las_pantallas_se_pintan(app, admin_client, client):
    assert b'Accesos a PythonAnywhere' in admin_client.get('/admin/accesos-paw').data
    assert b'Accesos a PAW' in admin_client.get('/admin').data
    app.config['ESPEJO_RECEPTOR'] = True
    pagina = client.get('/acceso?next=/manual').data.decode('utf-8')
    assert 'Pedir acceso' in pagina and '"/manual"' in pagina
    assert client.get('/acceso?next=//malo.com').data.decode('utf-8').count('"//malo.com"') == 0


def test_sin_acceso_solo_la_visualizacion(paw, client):
    assert client.get('/visualizacion').status_code == 200
    assert client.get('/api/bonos?estado=activo').status_code == 200
    assert client.get('/acceso').status_code == 200
    assert client.get('/admin/login').status_code == 200

    respuesta = client.get('/manual')
    assert respuesta.status_code == 302 and '/acceso' in respuesta.headers['Location']
    assert client.get('/api/engastado/propuestas').get_json()['acceso_requerido']
    assert client.post('/api/bonos', json={}).status_code == 401     # la Visualización solo lee


def test_solicitud_aprobada_entra_sola_y_caduca(paw, client, admin_client, monkeypatch):
    assert pedir(client).status_code == 201
    assert client.get('/api/acceso-paw/publico/estado').get_json()['estado'] == 'pendiente'
    assert client.get('/manual').status_code == 302

    resumen = admin_client.get('/api/acceso-paw/admin').get_json()
    assert [s['nombre'] for s in resumen['pendientes']] == ['Laura']
    assert 'secreto_hash' not in resumen['pendientes'][0]
    assert {d['clave'] for d in resumen['duraciones']} >= {'1s', '1m'}
    assert admin_client.get('/api/acceso-paw/pendientes').get_json()['pendientes'] == 1

    ident = resumen['pendientes'][0]['id']
    assert admin(admin_client, tipo='aprobar', id=ident, duracion='9x').status_code == 400
    respuesta = admin(admin_client, tipo='aprobar', id=ident, duracion='1m')
    assert respuesta.status_code == 200, respuesta.get_json()
    assert admin(admin_client, tipo='rechazar', id=ident).status_code == 400   # ya contestada

    assert client.get('/api/acceso-paw/publico/estado').get_json()['estado'] == 'dentro'
    assert client.get('/manual').status_code == 200

    # Pasado el mes, fuera
    luego = datetime.now() + timedelta(days=31)
    monkeypatch.setattr(acceso_paw, '_ahora', lambda: luego)
    assert client.get('/manual').status_code == 302


def test_solicitud_rechazada_no_entra(paw, client, admin_client):
    pedir(client)
    ident = admin_client.get('/api/acceso-paw/admin').get_json()['pendientes'][0]['id']
    assert admin(admin_client, tipo='rechazar', id=ident).status_code == 200
    assert client.get('/api/acceso-paw/publico/estado').get_json()['estado'] == 'rechazada'
    assert client.get('/manual').status_code == 302


def test_codigo_entra_y_se_puede_retirar(paw, client, admin_client):
    datos = admin(admin_client, tipo='codigo', nombre='Cliente visita', duracion='1d').get_json()
    codigo = datos['codigo']
    assert len(codigo) == 14 and codigo.count('-') == 2

    otro = paw.test_client()
    assert otro.post('/api/acceso-paw/publico/codigo', json={'codigo': 'AAAA-BBBB-CCCC'}).status_code == 403
    assert client.post('/api/acceso-paw/publico/codigo',
                       json={'codigo': codigo.replace('-', '').lower()}).status_code == 200
    assert client.get('/manual').status_code == 200

    accesos = admin_client.get('/api/acceso-paw/admin').get_json()['accesos']
    assert [a['nombre'] for a in accesos] == ['Cliente visita']
    assert admin(admin_client, tipo='revocar', id=accesos[0]['id']).status_code == 200
    assert client.get('/manual').status_code == 302
    assert client.post('/api/acceso-paw/publico/codigo', json={'codigo': codigo}).status_code == 403


def test_codigos_a_lo_loco_se_frenan(paw, client):
    for _ in range(acceso_paw._MAX_FALLOS):
        assert client.post('/api/acceso-paw/publico/codigo', json={'codigo': 'MAL'}).status_code == 403
    assert client.post('/api/acceso-paw/publico/codigo', json={'codigo': 'MAL'}).status_code == 429


def test_la_cookie_falsa_no_vale(paw, client, admin_client):
    admin(admin_client, tipo='codigo', nombre='X', duracion='1d')
    ident = admin_client.get('/api/acceso-paw/admin').get_json()['accesos'][0]['id']
    client.set_cookie(acceso_paw.COOKIE_ACCESO, f'{ident}.inventado')
    assert client.get('/manual').status_code == 302


def test_internas_piden_token(paw, monkeypatch):
    monkeypatch.setenv('DEPLOY_SECRET', TOKEN)
    cliente = paw.test_client()
    assert cliente.get('/api/internal/acceso-paw').status_code == 401
    datos = cliente.post('/api/internal/acceso-paw', headers={'X-Deploy-Token': TOKEN},
                         json={'tipo': 'codigo', 'nombre': 'Desde planta', 'duracion': '1s',
                               'por': 'Admin de planta'}).get_json()
    assert datos['success'] and datos['codigo']
    accesos = cliente.get('/api/internal/acceso-paw', headers={'X-Deploy-Token': TOKEN}).get_json()['accesos']
    assert accesos[0]['creado_por'] == 'Admin de planta'


def test_planta_gestiona_por_paw_sin_mandar_nombres(app, admin_client, monkeypatch):
    app.config['ESPEJO_PAW_URL'] = 'https://paw.example/api/internal/espejo-recibir'
    pedidas = []

    def falsa(_app, ruta, cuerpo=None):
        pedidas.append((ruta, cuerpo))
        if cuerpo is None:
            return {'success': True, 'pendientes': [], 'accesos': [], 'resueltas': [], 'duraciones': []}
        return {'success': True, 'caduca_at': '2027-01-01T00:00:00'}

    monkeypatch.setattr(buzon_paw, '_peticion', falsa)
    assert admin_client.get('/api/acceso-paw/admin').get_json()['en_paw'] is False
    assert admin(admin_client, tipo='aprobar', id='abc', duracion='1s').status_code == 200
    assert pedidas[-1] == ('/api/internal/acceso-paw',
                           {'tipo': 'aprobar', 'id': 'abc', 'duracion': '1s', 'por': 'Admin de planta'})


def test_planta_cuenta_las_solicitudes_que_le_dice_paw(app, admin_client, monkeypatch):
    monkeypatch.setattr(buzon_paw, '_peticion',
                        lambda _a, ruta, cuerpo=None: {'decisiones': [], 'solicitudes_acceso': 3})
    buzon_paw.hacer_ronda(app)
    assert admin_client.get('/api/acceso-paw/pendientes').get_json()['pendientes'] == 3
