"""Regenerar etiquetas no tira lo que se hizo a mano.

Una ED nueva que solo cambia longitudes tiene que salir con los mismos
números de etiqueta y las mismas reagrupaciones manuales que la anterior:
las etiquetas ya impresas y las cajas preparadas dependen de ello.
"""
import io
import sqlite3

import pandas as pd


ED10 = 'PRUEBA_ED10.xlsx'
ED11 = 'PRUEBA_ED11.xlsx'


def _excel(longitud_extra=0, sin=()):
    filas = [
        ('CAB-A', 'E1', 'T1', 100), ('CAB-A', 'E2', 'T1', 110),
        ('CAB-A', 'E3', 'T1', 120), ('CAB-B', 'E4', 'T2', 130),
        ('CAB-C', 'E5', 'T3', 140),
    ]
    filas = [f for f in filas if f[1] not in sin]
    df = pd.DataFrame({
        'Cod. cable': [f[0] for f in filas],
        'De Elemento Etiquetas': [f[1] for f in filas],
        'De Terminal': [f[2] for f in filas],
        'Longitud': [f[3] + longitud_extra for f in filas],
        'Sección': ['0.5'] * len(filas),
        'Descripción Cable': ['Cable'] * len(filas),
    })
    salida = io.BytesIO()
    df.to_excel(salida, index=False, sheet_name='Format')
    salida.seek(0)
    return salida


def _subir(admin_client, nombre, contenido):
    r = admin_client.post('/api/upload', data={'file': (contenido, nombre)},
                          content_type='multipart/form-data')
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _etiquetas(app, archivo):
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        return conn.execute(
            "SELECT numero_etiqueta, sub_numero, es_grupo_padre, COALESCE(es_padre_manual, 0), "
            "cod_cable, elemento, longitud FROM etiquetas_elementos "
            "WHERE archivo_excel = ? ORDER BY numero_etiqueta, sub_numero", (archivo,)
        ).fetchall()


def _numero(app, archivo, elemento):
    return next(f[0] for f in _etiquetas(app, archivo) if f[5] == elemento)


def _preparar_ed10_reagrupada(app, admin_client):
    _subir(admin_client, ED10, _excel())
    r = admin_client.post('/api/etiquetas/cargar_grupos', json={'archivo': ED10})
    assert r.get_json()['success']
    r = admin_client.post('/api/etiquetas/reagrupar_manual', json={
        'archivo': ED10, 'numero_padre': _numero(app, ED10, 'E1'),
        'hijos': [_numero(app, ED10, 'E2'), _numero(app, ED10, 'E3')],
    })
    assert r.get_json()['success'], r.get_json()
    return [f[:6] for f in _etiquetas(app, ED10)]


def test_resubir_el_mismo_excel_conserva_la_reagrupacion(app, admin_client):
    antes = _preparar_ed10_reagrupada(app, admin_client)

    data = _subir(admin_client, ED10, _excel(longitud_extra=5))

    despues = _etiquetas(app, ED10)
    assert [f[:6] for f in despues] == antes
    assert all(f[6] >= 105 for f in despues if f[4] != 'GRUPO_SERIE')
    resumen = data['etiquetas_resumen']
    assert resumen['reagrupaciones_heredadas'] == 1
    assert resumen['cambios']['renumeradas'] == []
    assert len(resumen['cambios']['datos']) == 5
    assert 'mismos números' in data['etiquetas_texto']


def test_ed_nueva_hereda_numeracion_y_reagrupacion(app, admin_client):
    antes = _preparar_ed10_reagrupada(app, admin_client)
    r = admin_client.post('/api/add_corte', json={'codigo_barras': 'H999', 'archivo': ED10})
    assert r.get_json()['success']

    _subir(admin_client, ED11, _excel(longitud_extra=5))
    r = admin_client.post('/api/add_corte', json={
        'codigo_barras': 'H999', 'archivo': ED11, 'forzar': True})
    data = r.get_json()

    assert data['success'], data
    assert [f[:6] for f in _etiquetas(app, ED11)] == antes
    assert data['etiquetas_resumen']['reagrupaciones_heredadas'] == 1
    assert '1 reagrupaciones manuales conservadas' in data['message']
    # La ED anterior no se toca
    assert [f[:6] for f in _etiquetas(app, ED10)] == antes


def test_etiquetas_solo_lista_la_ed_vigente(app, admin_client):
    _subir(admin_client, ED10, _excel())
    admin_client.post('/api/add_corte', json={'codigo_barras': 'H999', 'archivo': ED10})
    _subir(admin_client, ED11, _excel(longitud_extra=5))

    def nombres(url):
        return {f['nombre'] for f in admin_client.get(url).get_json()['files']}

    # Recién subida y sin código: Admin la ve (para asignarla), Etiquetas aún no
    assert nombres('/api/list_files') == {ED10, ED11}
    assert nombres('/api/list_files?solo_asignados=1') == {ED10}

    admin_client.post('/api/add_corte', json={
        'codigo_barras': 'H999', 'archivo': ED11, 'forzar': True})
    assert nombres('/api/list_files?solo_asignados=1') == {ED11}
    assert nombres('/api/list_files') == {ED10, ED11}


def test_reagrupacion_que_ya_no_cuadra_se_avisa_y_no_se_hace_a_medias(app, admin_client):
    _preparar_ed10_reagrupada(app, admin_client)

    data = _subir(admin_client, ED10, _excel(sin=('E3',)))

    filas = _etiquetas(app, ED10)
    assert not any(f[3] for f in filas)          # ningún padre manual
    assert all(f[1] == 0 for f in filas)         # ni hijos sueltos colgando
    resumen = data['etiquetas_resumen']
    assert resumen['reagrupaciones_heredadas'] == 0
    assert resumen['reagrupaciones_no_heredadas'] == ['CAB-A E1']
    assert resumen['cambios']['quitadas'] == ['CAB-A E3']
    assert 'NO conservadas' in data['etiquetas_texto']
