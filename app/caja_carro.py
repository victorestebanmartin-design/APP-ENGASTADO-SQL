"""
Devolver a la caja: un paquete con todos sus terminales puestos no vuelve al carro.

Debajo del carro está la caja donde acaban los paquetes. Si al devolver un
grupo un paquete ya tiene puestos TODOS sus terminales (los de cualquier
puesto), no tiene sentido dejarlo en el carro: va a la caja, y al acabar el
último terminal la caja ya está completa.

Lo decide el servidor al devolver cada grupo, con el candado del progreso del
bono: primero apunta lo que acaba de hacer ese terminal y después mira el
resto. Así, de dos puestos que acaban el mismo paquete a la vez, el segundo
ya ve lo del primero.

Nada de esto bloquea: es una indicación. Ante cualquier duda (Excel que no se
lee, orden con instrucciones de embalaje, dato antiguo) el paquete va al
carro, que es lo de siempre.
"""
import pandas as pd
from sqlalchemy import text

from app.excel_manager import _serie_str

CAJA = 'caja'
CARRO = 'carro'


def _texto(v):
    """Igual que _safe_str de agrupar_por_cable_elemento: NaN/None -> ''."""
    try:
        if pd.isna(v):
            return ''
    except (TypeError, ValueError):
        pass
    return '' if v is None else str(v)


def _vacio(v):
    try:
        if pd.isna(v):
            return True
    except (TypeError, ValueError):
        pass
    return str(v).strip() == ''


def _terminal_valido(v):
    t = str(v).strip().upper()
    return bool(t) and t not in ('S/T', 'NAN', 'NONE')


def agrupaciones_manuales(conn, archivo):
    """{(cod_cable, elemento): clave del bulto} de las agrupaciones manuales de
    etiquetas (padre + hijos), con el mismo criterio que datos_trabajo_v3: solo
    las que tienen padre e hijos, y fuera de las series."""
    filas = conn.execute(text(
        "SELECT numero_etiqueta, sub_numero, cod_cable, elemento "
        "FROM etiquetas_elementos "
        "WHERE archivo_excel = :archivo AND (COALESCE(es_padre_manual, 0) = 1 "
        "OR numero_etiqueta IN (SELECT numero_etiqueta FROM etiquetas_elementos "
        "WHERE archivo_excel = :archivo AND COALESCE(es_padre_manual, 0) = 1)) "
        "AND COALESCE(grupo_serie, '') = ''"
    ), {'archivo': archivo}).fetchall()
    grupos = {}
    for num, sub, cod, elem in filas:
        g = grupos.setdefault(num, {'padre': None, 'hijos': []})
        if sub and sub > 0:
            g['hijos'].append((cod, elem))
        else:
            g['padre'] = (cod, elem)
    resultado = {}
    for g in grupos.values():
        if not g['padre'] or not g['hijos']:
            continue
        clave = clave_bulto(*g['padre'])
        resultado[g['padre']] = clave
        for h in g['hijos']:
            resultado[h] = clave
    return resultado


def clave_bulto(cod_cable, elemento):
    """La misma clave que embalaje.clave_paquete y que engastado (cod|elemento).
    Una serie es GRUPO_SERIE|<serie>."""
    return f"{(cod_cable or '').strip()}|{(elemento or '').strip()}"


def terminales_por_bulto(df, agrupar_series=True, manuales=None):
    """{clave del bulto: {terminales que se engastan en él}} de un Excel de corte.

    Un bulto es lo que el operario coge del carro como un paquete: cable +
    elemento, una serie entera o una agrupación manual de etiquetas. Cuenta
    todo terminal de cualquier lado de sus cables, salvo los lados con '*'
    (ahí no se pone), igual que el engaste.
    """
    manuales = manuales or {}
    resultado = {}
    tiene_de = 'De Terminal' in df.columns
    tiene_para = 'Para Terminal' in df.columns
    for fila in df.to_dict('records'):
        if _vacio(fila.get('Cod. cable', '')) or _vacio(fila.get('Sección', fila.get('Seccion', ''))):
            continue
        cod = _texto(fila.get('Cod. cable', ''))
        elem = _texto(fila.get('De Elemento Etiquetas', 'Sin elemento'))
        serie = _serie_str(fila.get('Series')) if agrupar_series else ''
        if serie:
            clave = clave_bulto('GRUPO_SERIE', serie)
        else:
            clave = manuales.get((cod, elem)) or clave_bulto(cod, elem)
        terminales = resultado.setdefault(clave, set())
        if tiene_de and _terminal_valido(fila.get('De Terminal', '')) \
                and not str(fila.get('De Elemento', '')).strip().endswith('*'):
            terminales.add(str(fila.get('De Terminal')).strip().upper())
        if tiene_para and _terminal_valido(fila.get('Para Terminal', '')) \
                and not str(fila.get('Para Elemento', '')).strip().endswith('*'):
            terminales.add(str(fila.get('Para Terminal')).strip().upper())
    return resultado


def apuntar_hechos(progreso, terminal, carro_key, claves):
    """Añade al progreso del bono los bultos que ese terminal ha hecho en ese
    carro. Solo suma: un grupo devuelto no deshace otro."""
    datos = progreso.setdefault(terminal, {
        'estado': 'en_proceso', 'carros_completados': []})
    por_carro = datos.setdefault('paquetes_hechos_por_carro', {})
    hechos = list(por_carro.get(str(carro_key)) or [])
    for c in claves:
        if c and c not in hechos:
            hechos.append(c)
    por_carro[str(carro_key)] = hechos


def _datos_terminal(progreso, terminal):
    datos = (progreso or {}).get(terminal)
    if datos is None:
        t = terminal.upper()
        for k, v in (progreso or {}).items():
            if str(k).upper() == t:
                return v or {}
    return datos or {}


def terminal_hecho(progreso, terminal, carro_key, clave):
    """¿Ese terminal ya está puesto en ese bulto de ese carro?"""
    datos = _datos_terminal(progreso, terminal)
    carro_key = str(carro_key)
    if clave in ((datos.get('paquetes_hechos_por_carro') or {}).get(carro_key) or []):
        return True
    if carro_key in (datos.get('carros_con_pendientes') or {}):
        return False
    if carro_key in {str(c) for c in (datos.get('carros_completados') or [])}:
        return True
    return datos.get('estado') == 'completado'


def destinos(claves, terminales_bulto, progreso, carro_key, trabajable, terminal_actual):
    """{clave: 'caja' | 'carro'} de los bultos que se devuelven.

    A la caja solo si TODOS sus terminales que alguien puede engastar
    (`trabajable`) están hechos en este carro. El que se está devolviendo
    cuenta siempre, aunque ya no esté en ninguna máquina.
    """
    resultado = {}
    actual = (terminal_actual or '').upper()
    for clave in claves:
        todos = terminales_bulto.get(clave)
        if not todos:
            resultado[clave] = CARRO      # no se sabe qué lleva: lo de siempre
            continue
        requeridos = {t for t in todos if trabajable(t)}
        if actual in todos:
            requeridos.add(actual)
        completo = bool(requeridos) and all(
            terminal_hecho(progreso, t, carro_key, clave) for t in requeridos)
        resultado[clave] = CAJA if completo else CARRO
    return resultado


def sin_caja_por_embalaje(conn, codigo_corte):
    """(todo_al_carro, claves con observación) según las instrucciones de embalaje.

    Si el corte se reparte en varias cajas, la de debajo del carro no es la
    buena para todos: todo al carro, como siempre. Un paquete con observación
    de embalaje también va al carro: alguien tiene que leerla al embalar.
    """
    from app import embalaje
    if not codigo_corte:
        return False, set()
    reparto = embalaje.reparto_activo(conn, codigo_corte)
    if reparto and (reparto.get('num_cajas') or 1) > 1:
        return True, set()
    obs = embalaje.observaciones(conn, codigo_corte)
    return False, {c for c, t in obs.items() if (t or '').strip()}
