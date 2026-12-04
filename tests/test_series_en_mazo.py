"""Series en mazo: una sola etiqueta por serie, sin sub-etiqueta por cable.

La cortadora no sabe de series: cada cable sale en el paquete de su (cable,
elemento), con la etiqueta antigua del cortador. La serie se monta en el
reetiquetado sacando sus marcas de esos paquetes, así que la hoja no imprime
1.01, 1.02...: solo la de la serie, y una por sección si mezcla secciones.
"""
import io
import sqlite3

import pandas as pd

from app.colisiones_etiquetas import detectar_colisiones, etiqueta_de, mazos_de_serie
from app.routes.etiquetas import generar_html_etiquetas_impresion

ARCHIVO = 'MAZO_ED01.xlsx'


def _excel(filas):
    """filas: (cable, elemento, serie, sección, marca)."""
    df = pd.DataFrame({
        'Cod. cable': [f[0] for f in filas],
        'De Elemento Etiquetas': [f[1] for f in filas],
        'Series': [f[2] for f in filas],
        'Sección': [f[3] for f in filas],
        'Cable / Marca': [f[4] for f in filas],
        'De Terminal': ['T1'] * len(filas),
        'Longitud': [0.5] * len(filas),
        'Descripción Cable': ['Cable'] * len(filas),
    })
    salida = io.BytesIO()
    df.to_excel(salida, index=False, sheet_name='Format')
    salida.seek(0)
    return salida


MISMA_SECCION = [
    ('CAB-A', 'K2', 'BORNAS', '0.5', '101'),
    ('CAB-A', 'K2', 'BORNAS', '0.5', '102'),
    ('CAB-A', 'K2', None, '0.5', '900'),     # suelto en el mismo paquete de la cortadora
    ('CAB-A', 'X1', 'BORNAS', '0.5', '205'),
    ('CAB-B', 'X4', None, '0.5', '310'),
]

DOS_SECCIONES = [
    ('CAB-A', 'K2', 'CENTRAL', '0.5', '101'),
    ('CAB-B', 'K3', 'CENTRAL', '1', '102'),
    ('CAB-A', 'X1', 'CENTRAL', '0.5', '103'),
]


def _cargar(admin_client, app, filas):
    r = admin_client.post('/api/upload', data={'file': (_excel(filas), ARCHIVO)},
                          content_type='multipart/form-data')
    assert r.status_code == 200, r.get_json()
    r = admin_client.post('/api/etiquetas/cargar_grupos', json={'archivo': ARCHIVO})
    datos = r.get_json()
    assert datos['success'], datos
    return datos['grupos']


def _filas_bd(app):
    with sqlite3.connect(app.config['DB_PATH']) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(f) for f in conn.execute(
            "SELECT * FROM etiquetas_elementos WHERE archivo_excel = ? "
            "ORDER BY numero_etiqueta, sub_numero", (ARCHIVO,))]


def test_serie_de_una_seccion_va_toda_bajo_la_etiqueta_de_la_serie(admin_client, app):
    _cargar(admin_client, app, MISMA_SECCION)
    filas = _filas_bd(app)
    padre = next(f for f in filas if f['cod_cable'] == 'GRUPO_SERIE')
    miembros = [f for f in filas if f['grupo_serie'] == 'BORNAS' and f['sub_numero'] > 0]
    assert padre['sub_etiqueta'] is None
    assert len(miembros) == 2                       # sigue habiendo una fila por (cable, elemento)
    assert {m['sub_etiqueta'] for m in miembros} == {0}
    assert {etiqueta_de(m) for m in miembros} == {str(padre['numero_etiqueta'])}
    sueltas = [f for f in filas if not f['grupo_serie']]
    assert all(f['sub_etiqueta'] is None for f in sueltas)


def test_serie_con_secciones_distintas_lleva_una_subetiqueta_por_seccion(admin_client, app):
    _cargar(admin_client, app, DOS_SECCIONES)
    miembros = {f['elemento']: f for f in _filas_bd(app) if f['sub_numero'] > 0}
    assert miembros['K2']['sub_etiqueta'] == miembros['X1']['sub_etiqueta']
    assert {m['sub_etiqueta'] for m in miembros.values()} == {1, 2}


def test_la_hoja_solo_imprime_la_etiqueta_de_la_serie(admin_client, app):
    grupos = _cargar(admin_client, app, MISMA_SECCION)
    html = generar_html_etiquetas_impresion(grupos, ARCHIVO)
    num = next(g['numero_etiqueta'] for g in grupos if g['cod_cable'] == 'GRUPO_SERIE')
    assert f'★ {num}<' in html
    assert f'>{num}.01<' not in html and f'>{num}.02<' not in html
    assert 'etiqueta-reserva"' not in html          # el suelto del mismo paquete ya no colisiona
    assert html.count('<div class="etiqueta"') == 3   # serie + 2 sueltas
    assert 'Total de etiquetas: 3' in html


def test_la_hoja_imprime_una_por_seccion(admin_client, app):
    grupos = _cargar(admin_client, app, DOS_SECCIONES)
    html = generar_html_etiquetas_impresion(grupos, ARCHIVO)
    assert html.count('>1.01<') == 1 and html.count('>1.02<') == 1
    assert '>1.03<' not in html


def _e(num, sub, cod, elem, n=1, serie=None, sub_etq=None, sec='0.5'):
    return {'numero_etiqueta': num, 'sub_numero': sub, 'cod_cable': cod, 'elemento': elem,
            'num_cables': n, 'grupo_serie': serie, 'sub_etiqueta': sub_etq, 'seccion': sec,
            'es_grupo_padre': 1 if cod == 'GRUPO_SERIE' else 0}


def test_mazos_dicen_de_que_paquete_sale_cada_cable():
    etiquetas = [
        _e(1, 0, 'GRUPO_SERIE', 'BORNAS', serie='BORNAS'),
        _e(1, 1, 'C1', 'X1', n=1, serie='BORNAS', sub_etq=0, sec='1'),
        _e(1, 2, 'C1', 'K2', n=2, serie='BORNAS', sub_etq=0),
        _e(2, 0, 'C1', 'K2', n=3),
    ]
    assert detectar_colisiones(etiquetas) == []
    [m] = mazos_de_serie(etiquetas)
    assert (m['etiqueta'], m['serie'], m['num_cables']) == ('1', 'BORNAS', 3)
    # Por sección y luego elemento: el orden en que corta la máquina
    assert [(o['elemento'], o['etiqueta_paquete']) for o in m['origenes']] == [('K2', '2'), ('X1', None)]


def test_etiquetas_de_antes_siguen_como_estaban():
    viejas = [_e(1, 0, 'GRUPO_SERIE', 'S', serie='S'), _e(1, 1, 'C1', 'K2', serie='S'), _e(2, 0, 'C1', 'K2')]
    assert mazos_de_serie(viejas) == []
    assert etiqueta_de(viejas[1]) == '1.01'
    assert len(detectar_colisiones(viejas)) == 1


def test_reetiquetado_dice_que_marcas_sacar_de_cada_paquete(admin_client, app):
    _cargar(admin_client, app, MISMA_SECCION)
    r = admin_client.post('/api/manguitos/reetiquetado', json={'archivo': ARCHIVO}).get_json()
    assert r['success'] and r['colisiones'] == []
    [m] = r['mazos']
    assert m['serie'] == 'BORNAS' and m['num_cables'] == 3
    origenes = {o['elemento']: o for o in m['origenes']}
    assert origenes['K2']['etiqueta_paquete'] is not None     # comparte paquete con el suelto
    assert origenes['X1']['etiqueta_paquete'] is None          # solo de serie: etiqueta del cortador
    assert [c['marca'] for c in origenes['K2']['cables']] == ['101', '102']
    assert [c['marca'] for c in origenes['X1']['cables']] == ['205']
