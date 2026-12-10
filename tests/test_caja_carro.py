"""
Devolver a la caja (app/caja_carro.py, /api/bonos/<bono>/devolucion).

Lo que se vigila:
  - Un paquete va a la caja solo cuando TODOS sus terminales están puestos en
    ese carro, sean del puesto que sean.
  - Lo hecho en cada grupo queda apuntado: el otro puesto lo ve aunque el
    primero siga a mitad de carro.
  - Una serie es un bulto: cuentan los terminales de todos sus cables.
  - Terminales sin máquina, pelados y lados con '*' no cuentan.
  - Con reparto en varias cajas, u observación de embalaje, todo al carro.
  - Lo que no se ha hecho («No lo tengo») vuelve al carro.
"""
import pandas as pd
import pytest
from sqlalchemy import text

from app import caja_carro
from app.routes.base import db
from app.routes.progreso import leer_progreso


def _sql(app, sentencia, **p):
    with app.app_context(), db.engine.begin() as conn:
        conn.execute(text(sentencia), p)


COLUMNAS = ['Cod. cable', 'Sección', 'De Elemento', 'De Elemento Etiquetas',
            'De Terminal', 'Para Elemento', 'Para Terminal', 'Series']


@pytest.fixture
def planta(app):
    """Bono B1, orden o1 (corte H01, carro 1). T1 y T2 en la máquina m1, T3 en m2;
    T9 no está en ninguna máquina.
      C1|X1: T1 de un lado, T2 del otro
      C2|X3: solo T1 (el otro lado lleva '*': ahí no se pone T2)
      C5|X9: T1 y T9 (sin máquina)
      serie S1: C3 con T1, C4 con T3
    """
    _sql(app, "INSERT INTO puestos (id, nombre) VALUES ('p1', 'Puesto 1')")
    _sql(app, "INSERT INTO maquinas (id, puesto_id, nombre, activo) VALUES ('m1', 'p1', 'M1', 1)")
    _sql(app, "INSERT INTO maquinas (id, puesto_id, nombre, activo) VALUES ('m2', 'p1', 'M2', 1)")
    for m, t in (('m1', 'T1'), ('m1', 'T2'), ('m2', 'T3')):
        _sql(app, "INSERT INTO maquinas_terminales (maquina_id, terminal_codigo) VALUES (:m, :t)", m=m, t=t)
    pd.DataFrame([
        ['C1', '1', 'X1', 'X1', 'T1', 'X2', 'T2', None],
        ['C2', '1', 'X3', 'X3', 'T1', 'X4*', 'T2', None],
        ['C5', '1', 'X9', 'X9', 'T1', 'X8', 'T9', None],
        ['C3', '1', 'X5', 'X5', 'T1', 'X6', '', 'S1'],
        ['C4', '1', 'X7', 'X7', 'T3', 'X8', '', 'S1'],
    ], columns=COLUMNAS).to_excel(f"{app.config['UPLOAD_FOLDER']}/h01.xlsx", index=False)
    _sql(app, "INSERT INTO bonos (id, nombre) VALUES ('b1', 'B1')")
    _sql(app, "INSERT INTO ordenes_produccion (id, codigo_corte, bono_id, numero, descripcion, cantidad, "
              "archivo_excel) VALUES ('o1', 'H01', 'b1', '600', 'Mazo', 1, 'h01.xlsx')")
    return app


def _devolver(client, terminal, hechos, devolver=None, carro=1):
    r = client.post('/api/bonos/B1/devolucion', json={
        'terminal': terminal, 'carro': carro, 'archivo': 'h01.xlsx', 'orden_id': 'o1',
        'hechos': hechos, 'devolver': devolver if devolver is not None else hechos})
    assert r.status_code == 200
    return r.get_json()['destinos']


def test_el_primero_lo_deja_en_el_carro_y_el_ultimo_lo_mete_en_la_caja(planta, client):
    assert _devolver(client, 'T1', ['C1|X1']) == {'C1|X1': 'carro'}
    assert _devolver(client, 'T2', ['C1|X1']) == {'C1|X1': 'caja'}


def test_lo_hecho_por_grupos_queda_apuntado(planta, client):
    _devolver(client, 'T1', ['C1|X1'])
    with planta.app_context():
        hechos = leer_progreso('B1')['T1']['paquetes_hechos_por_carro']
    assert hechos == {'1': ['C1|X1']}


def test_terminal_que_ya_acabo_el_carro_cuenta(planta, client):
    client.post('/api/bonos/B1/progreso', json={'terminal': 'T2', 'carro': 1})
    assert _devolver(client, 'T1', ['C1|X1']) == {'C1|X1': 'caja'}


def test_otro_carro_no_cuenta(planta, client):
    _devolver(client, 'T2', ['C1|X1'], carro=2)
    assert _devolver(client, 'T1', ['C1|X1']) == {'C1|X1': 'carro'}


def test_lado_con_asterisco_y_terminal_sin_maquina_no_cuentan(planta, client):
    assert _devolver(client, 'T1', ['C2|X3', 'C5|X9']) == {'C2|X3': 'caja', 'C5|X9': 'caja'}


def test_serie_cuenta_los_terminales_de_todos_sus_cables(planta, client):
    assert _devolver(client, 'T1', ['GRUPO_SERIE|S1']) == {'GRUPO_SERIE|S1': 'carro'}
    assert _devolver(client, 'T3', ['GRUPO_SERIE|S1']) == {'GRUPO_SERIE|S1': 'caja'}


def test_lo_no_hecho_vuelve_al_carro(planta, client):
    client.post('/api/bonos/B1/progreso', json={'terminal': 'T2', 'carro': 1})
    d = _devolver(client, 'T1', hechos=['C2|X3'], devolver=['C1|X1', 'C2|X3'])
    assert d == {'C1|X1': 'carro', 'C2|X3': 'caja'}


def test_terminal_con_pendientes_en_el_carro_no_cuenta_lo_que_no_apunto(planta, client):
    client.post('/api/bonos/B1/progreso/parcial', json={
        'terminal': 'T2', 'carro': 1, 'paquetes_pendientes': [{'cod_cable': 'C1', 'elemento': 'X1'}]})
    assert _devolver(client, 'T1', ['C1|X1']) == {'C1|X1': 'carro'}


def test_reparto_en_varias_cajas_todo_al_carro(planta, client):
    _sql(planta, "INSERT INTO embalaje_repartos (id, codigo_corte, num_cajas) VALUES ('r1', 'H01', 2)")
    _devolver(client, 'T1', ['C1|X1'])
    assert _devolver(client, 'T2', ['C1|X1']) == {'C1|X1': 'carro'}


def test_reparto_de_una_caja_si_va_a_la_caja(planta, client):
    _sql(planta, "INSERT INTO embalaje_repartos (id, codigo_corte, num_cajas) VALUES ('r1', 'H01', 1)")
    _devolver(client, 'T1', ['C1|X1'])
    assert _devolver(client, 'T2', ['C1|X1']) == {'C1|X1': 'caja'}


def test_paquete_con_observacion_de_embalaje_va_al_carro(planta, client):
    _sql(planta, "INSERT INTO embalaje_observaciones (codigo_corte, clave, texto) "
                 "VALUES ('H01', 'C2|X3', 'Con bolsa')")
    assert _devolver(client, 'T1', ['C2|X3', 'C5|X9']) == {'C2|X3': 'carro', 'C5|X9': 'caja'}


def test_sin_excel_todo_al_carro(planta, client):
    r = client.post('/api/bonos/B1/devolucion', json={
        'terminal': 'T1', 'carro': 1, 'archivo': 'no_existe.xlsx', 'hechos': ['C2|X3'],
        'devolver': ['C2|X3']})
    assert r.get_json()['destinos'] == {'C2|X3': 'carro'}


def test_agrupacion_manual_es_un_bulto():
    df = pd.DataFrame([
        ['C1', '1', 'P', 'P', 'T1', 'Z', '', None],
        ['C2', '1', 'H', 'H', 'T2', 'Z', '', None],
    ], columns=COLUMNAS)
    bultos = caja_carro.terminales_por_bulto(
        df, manuales={('C1', 'P'): 'C1|P', ('C2', 'H'): 'C1|P'})
    assert bultos == {'C1|P': {'T1', 'T2'}}


def test_series_desactivadas_cada_cable_es_su_paquete():
    df = pd.DataFrame([['C3', '1', 'X5', 'X5', 'T1', 'X6', '', 'S1']], columns=COLUMNAS)
    assert caja_carro.terminales_por_bulto(df, agrupar_series=False) == {'C3|X5': {'T1'}}
