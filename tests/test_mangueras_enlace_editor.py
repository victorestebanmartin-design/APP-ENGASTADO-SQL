"""El operario propone cambios con «Proponer cambio»; el editor administrativo
solo se le enseña a Admin. Un operario que entraba en el editor vacío para pedir
un cambio veía «Ningún Excel abierto» y creía que faltaba el Excel del corte."""


def test_operario_no_ve_el_editor_administrativo(client):
    html = client.get('/mangueras').get_data(as_text=True)
    assert 'Editor administrativo' not in html
    assert 'Editar preparación y descargar Excel' not in html
    assert 'Proponer cambio' in html


def test_admin_si_ve_el_editor_administrativo(admin_client):
    html = admin_client.get('/mangueras').get_data(as_text=True)
    assert 'Editor administrativo' in html
    assert 'Editar preparación y descargar Excel' in html


def test_editor_vacio_explica_como_proponer(client, admin_client):
    vacio = client.get('/mangueras/editor').get_data(as_text=True)
    assert 'Proponer cambio' in vacio
    propuesta = client.get('/mangueras/editor?proponer=1&archivo=x.xlsx&fila=2').get_data(as_text=True)
    assert 'Este es el editor de administración' not in propuesta
    assert 'Este es el editor de administración' not in admin_client.get('/mangueras/editor').get_data(as_text=True)
