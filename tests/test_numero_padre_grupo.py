"""El número del padre de un grupo se busca por cable + elemento.

Dos agrupaciones manuales pueden tener padre con el mismo elemento y cables
distintos. En el Zefiro, el 641H002 (640C10023/F10, etiqueta 32) enseñaba
«coge el paquete 18», que es el de 640C10021A/F10: el padre se buscaba solo
por elemento y salía el primero por número.
"""
import os


def test_el_padre_del_grupo_se_busca_tambien_por_cable():
    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ruta = os.path.join(raiz, 'static', 'js', 'v3', 'v3-paquete-expandido.js')
    with open(ruta, encoding='utf-8') as f:
        js = f.read()
    trozo = js[js.index('const padres = gruposEtiquetas2.filter('):][:200]
    assert 'g.cod_cable === paquete.cod_cable' in trozo
