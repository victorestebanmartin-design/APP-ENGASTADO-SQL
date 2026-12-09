"""
Herramienta enviada a calibración y su sustituta (app/calibracion.py).

Sin sustituta no se engasta; con ella se engasta confirmándola en pantalla y el
report lleva su matrícula. La original vuelve pasándola por un lector (de
cualquier puesto) o con un supervisor, y con el mes nuevo de inspección.
"""
import json
import os
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from app.routes.base import db
from tests.test_maquinas_rfid import TAG, _guardar_lector, _pasar, _sql, planta  # noqa: F401

FUTURO = '2099-01'


def _post(client, accion, maquina='m1', **cuerpo):
    cuerpo.setdefault('operario', 'Ana')
    cuerpo.setdefault('puesto_id', 'p1')
    return client.post(f'/api/maquinas/{maquina}/calibracion/{accion}', json=cuerpo)


def _situacion(client, maquina='m1'):
    return client.get(f'/api/maquinas/{maquina}/inspeccion').get_json()


def _datos_trabajo(client):
    return client.get('/api/datos_trabajo_v3?archivo=x.xlsx&terminal=T1&maquina=m1&iniciar_sesion=true')


def _eventos(maquina='m1'):
    with db.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(
            "SELECT * FROM maquinas_calibracion WHERE maquina_id = :m ORDER BY fecha, rowid"),
            {'m': maquina}).mappings()]


def _supervisor(admin_client, nombre='Sara', clave='clave-sara-1'):
    from werkzeug.security import generate_password_hash
    _sql("INSERT INTO operarios (id, nombre, clave_personal_hash, modulos_permitidos) "
         "VALUES ('sup1', :n, :h, :mod)", n=nombre, h=generate_password_hash(clave),
         mod=json.dumps(['engastado', 'ensayos_supervisor']))
    return 'sup1', clave


@pytest.fixture
def enviada(planta, client):
    _sql("UPDATE maquinas SET inspeccion_valida_hasta = '2020-01' WHERE id = 'm1'")
    assert _post(client, 'enviar').get_json()['estado'] == 'en_calibracion'
    return planta


# ==================== enviar y sustituta ====================

def test_enviada_sin_sustituta_bloquea_en_pantalla_y_en_servidor(enviada, client):
    d = _situacion(client)
    assert d['estado'] == 'en_calibracion' and d['bloquea'] is True and d['consejo']
    assert d['calibracion']['sustituta'] is None
    r = _datos_trabajo(client)
    assert r.status_code == 409 and r.get_json()['estado_inspeccion'] == 'en_calibracion'
    # Lo apuntado guarda quién y hasta cuándo valía la original
    ev = _eventos()[0]
    assert (ev['tipo'], ev['operario'], ev['inspeccion_hasta'], ev['maquina_matricula']) == \
           ('enviada', 'Ana', '2020-01', 'M-001')


def test_no_se_envia_dos_veces(enviada, client):
    assert _post(client, 'enviar').status_code == 409


def test_sustituta_lleva_siempre_el_prefijo_y_solo_numeros(enviada, client):
    for mal in ('', '12a4', 'TENCRIMP-12'):
        r = _post(client, 'sustituta', numero=mal, valida_hasta=FUTURO)
        assert r.status_code == 400, mal
    r = _post(client, 'sustituta', numero=' 1234 ', valida_hasta=FUTURO)
    d = r.get_json()
    assert d['success'] and d['estado'] == 'sustituta' and d['bloquea'] is False
    assert d['calibracion']['sustituta'] == {'matricula': 'mrkTENCRIM1234', 'valida_hasta': FUTURO}
    assert _datos_trabajo(client).status_code != 409


def test_sustituta_con_calibracion_pasada_no_se_acepta(enviada, client):
    r = _post(client, 'sustituta', numero='1234', valida_hasta='2020-05')
    assert r.status_code == 400 and 'ya ha pasado' in r.get_json()['motivo']
    assert _post(client, 'sustituta', numero='1234', valida_hasta='').status_code == 400


def test_sustituta_que_caduca_avisa_y_luego_bloquea(enviada, client):
    from app import calibracion
    _post(client, 'sustituta', numero='77', valida_hasta=FUTURO)
    with db.engine.connect() as conn:
        aviso = calibracion.situacion(conn, 'm1', hoy=datetime(2098, 12, 15).date())
        caducada = calibracion.situacion(conn, 'm1', hoy=datetime(2099, 2, 1).date())
    assert aviso['estado'] == 'sustituta_aviso' and aviso['bloquea'] is False
    assert 'mrkTENCRIM77' in aviso['motivo']
    assert caducada['estado'] == 'sustituta_caducada' and caducada['bloquea'] is True


def test_una_sustituta_no_puede_estar_en_dos_maquinas(enviada, client):
    _post(client, 'sustituta', numero='55', valida_hasta=FUTURO)
    _post(client, 'enviar', maquina='m2')
    r = _post(client, 'sustituta', maquina='m2', numero='55', valida_hasta=FUTURO)
    assert r.status_code == 409 and 'AMP ROJA' in r.get_json()['motivo']
    # Cambiar la de la misma máquina por otra sí se puede
    assert _post(client, 'sustituta', numero='56', valida_hasta=FUTURO).get_json()['success']
    assert _situacion(client)['calibracion']['sustituta']['matricula'] == 'mrkTENCRIM56'


def test_sin_enviar_no_hay_sustituta_ni_devolucion(planta, client):
    assert _post(client, 'sustituta', numero='1', valida_hasta=FUTURO).status_code == 409
    assert _situacion(client)['calibracion'] is None


# ==================== report ====================

def test_el_report_lleva_la_matricula_de_la_sustituta(enviada, client):
    _post(client, 'sustituta', numero='1234', valida_hasta=FUTURO)
    _sql("INSERT INTO bonos (id, nombre) VALUES ('b1', 'B1')")
    r = client.post('/api/bonos/B1/progreso', json={'terminal': 'T1', 'carro': 1, 'operario': 'Ana',
                                                    'maquina_id': 'm1', 'maquina_origen': 'rfid'})
    reg = r.get_json()['progreso_actual']['carros_registro']['1']
    assert (reg['maquina_nombre'], reg['maquina_matricula'], reg['maquina_origen']) == \
           ('AMP ROJA', 'mrkTENCRIM1234', 'sustituta')


# ==================== devolución ====================

def test_devolver_sin_lectura_ni_supervisor_no_vale(enviada, client):
    r = _post(client, 'devolver', inspeccion=FUTURO)
    assert r.status_code == 403 and r.get_json()['consejo']
    assert _situacion(client)['calibracion'] is not None


def test_devolver_pasandola_por_cualquier_lector(enviada, client):
    _post(client, 'sustituta', numero='1234', valida_hasta=FUTURO)
    # El lector es de otro puesto: también vale
    _guardar_lector(enviada, puesto_id='p9')
    since = client.get('/api/maquinas/m1/calibracion/lectura').get_json()['ahora']
    assert _pasar(client, TAG).status_code == 200
    assert client.get('/api/maquinas/m1/calibracion/lectura', query_string={'since': since}).get_json()['leida']

    assert _post(client, 'devolver', inspeccion='2020-01').status_code == 400   # mes pasado
    d = _post(client, 'devolver', inspeccion=FUTURO).get_json()
    assert d['success'] and d['calibracion'] is None and d['estado'] == 'vigente'
    ev = _eventos()[-1]
    assert (ev['tipo'], ev['via'], ev['inspeccion_nueva']) == ('devuelta', 'rfid', FUTURO)
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT inspeccion_valida_hasta FROM maquinas WHERE id='m1'")).scalar() == FUTURO
    assert _datos_trabajo(client).status_code != 409


def test_una_lectura_vieja_no_vale_para_devolver(enviada, client):
    viejo = (datetime.now() - timedelta(minutes=30)).isoformat()
    with open(os.path.join(enviada.config['DATA_DIR'], 'rfid_maquina_lecturas.json'), 'w', encoding='utf-8') as f:
        json.dump({'p1': {'maquina_id': 'm1', 'ts': viejo}}, f)
    assert _post(client, 'devolver', inspeccion=FUTURO).status_code == 403


def test_devolver_con_supervisor(enviada, client, admin_client):
    sup, clave = _supervisor(admin_client)
    r = _post(client, 'devolver', inspeccion=FUTURO, usuario=sup, clave='mala')
    assert r.status_code == 403
    _sql("INSERT INTO operarios (id, nombre, clave_personal_hash) VALUES ('o9', 'Luis', :h)",
         h=__import__('werkzeug.security').security.generate_password_hash('clave-luis'))
    r = _post(client, 'devolver', inspeccion=FUTURO, usuario='o9', clave='clave-luis')
    assert r.status_code == 403 and 'supervisor' in r.get_json()['motivo']

    d = _post(client, 'devolver', inspeccion=FUTURO, usuario=sup, clave=clave).get_json()
    assert d['success'] and d['calibracion'] is None
    ev = _eventos()[-1]
    assert (ev['via'], ev['supervisor']) == ('supervisor', 'Sara')


def test_el_registro_no_se_puede_tocar(enviada):
    with pytest.raises(Exception):
        _sql("UPDATE maquinas_calibracion SET operario = 'otro'")
    with pytest.raises(Exception):
        _sql("DELETE FROM maquinas_calibracion")


# ==================== ensayo de tracción ====================

def test_cambiar_de_herramienta_pide_ensayo_otra_vez(enviada, client, admin_client):
    from app import ensayos
    _sql("UPDATE maquinas SET ensayo_frecuencia = 'mensual' WHERE id = 'm1'")
    _sql("INSERT INTO ensayos_especificaciones (terminal_codigo, seccion, fuerza_min_n) VALUES ('T1', '1.5', 100)")
    with db.engine.begin() as conn:
        ensayos.registrar_ensayo(conn, 'm1', 'T1', '1.5', 150, 'Ana')
        assert ensayos.estado(conn, 'm1', 'T1')['estado'] == 'ok'

    _post(client, 'sustituta', numero='1234', valida_hasta=FUTURO)
    with db.engine.connect() as conn:
        est = ensayos.estado(conn, 'm1', 'T1')
    assert est['bloquea'] and est['motivo_ensayo'] == 'cambio_herramienta'
    assert 'calibración' in est['motivo']

    with db.engine.begin() as conn:
        ensayos.registrar_ensayo(conn, 'm1', 'T1', '1.5', 150, 'Ana')
    sup, clave = _supervisor(admin_client)
    _post(client, 'devolver', inspeccion=FUTURO, usuario=sup, clave=clave)
    with db.engine.connect() as conn:
        assert ensayos.estado(conn, 'm1', 'T1')['motivo_ensayo'] == 'cambio_herramienta'


def test_sin_ensayo_configurado_no_apunta_nada_en_ensayos(enviada, client):
    _post(client, 'sustituta', numero='1234', valida_hasta=FUTURO)
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM ensayos_traccion")).scalar() == 0


# ==================== ficha ====================

def test_la_ficha_ensena_la_sustituta(enviada, client, admin_client):
    _post(client, 'sustituta', numero='1234', valida_hasta=FUTURO)
    maquinas = admin_client.get('/api/maquinas').get_json()
    lista = maquinas.get('maquinas', maquinas) if isinstance(maquinas, dict) else maquinas
    m1 = next(m for m in lista if m['id'] == 'm1')
    assert m1['calibracion_envio_id'] and m1['calibracion_sustituta'] == 'mrkTENCRIM1234'
