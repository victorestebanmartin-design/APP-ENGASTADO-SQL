"""
Etiquetas que la máquina de corte junta en un solo paquete.

La máquina agrupa por (código de cable, elemento) sin mirar la serie. Si el
mismo elemento con el mismo cable está en dos etiquetas (en la serie 1 y en la
serie 2, o en una serie y suelto), sale un único paquete físico para todas.

Solución: una etiqueta «principal» se queda en la zona normal de la hoja (la
que pega el cortador) y las demás pasan a «reserva», al final de la hoja, para
reetiquetar antes del guiado de manguitos. La hoja de etiquetas y el aviso del
guiado usan esta misma función: tienen que coincidir siempre en cuál es la
principal.

Series en mazo (etiquetas generadas desde 2026-12): la cortadora no sabe de
series, así que sus cables salen dentro del paquete de su (cable, elemento),
con la etiqueta antigua del cortador. La serie no imprime una sub-etiqueta por
cable: se monta en el reetiquetado sacando esas marcas de cada paquete y
juntándolas bajo una sola etiqueta (una por sección si la serie mezcla
secciones). En BD lo marca `sub_etiqueta`: NULL = como antes (la sub-etiqueta
es sub_numero), 0 = va bajo la etiqueta de la serie, k = sub-etiqueta de su
sección. Las filas siguen existiendo una por (cable, elemento): engastado,
embalaje y el report necesitan saber qué cables lleva la serie.
"""

COD_GRUPO_SERIE = 'GRUPO_SERIE'


def etiqueta_texto(numero, sub_numero):
    """'1.07' para una sub-etiqueta de serie, '24' para una suelta."""
    try:
        sub = int(sub_numero or 0)
    except (TypeError, ValueError):
        sub = 0
    return f"{numero}.{str(sub).zfill(2)}" if sub > 0 else str(numero)


def sub_impreso(e):
    """Sub-número que lleva impreso la etiqueta de esta fila (0 = ninguno)."""
    se = e.get('sub_etiqueta')
    if se is not None and str(se).strip() != '':
        try:
            return int(se)
        except (TypeError, ValueError):
            pass
    try:
        return int(e.get('sub_numero') or 0)
    except (TypeError, ValueError):
        return 0


def etiqueta_de(e):
    """Texto de la etiqueta impresa que corresponde a esta fila: '1', '1.02', '24'."""
    return etiqueta_texto(e.get('numero_etiqueta'), sub_impreso(e))


def va_en_mazo(e):
    """Cable de serie sin etiqueta propia: se saca de su paquete y va al mazo."""
    try:
        sub = int(e.get('sub_numero') or 0)
    except (TypeError, ValueError):
        sub = 0
    return (_en_serie(e) and sub > 0 and e.get('sub_etiqueta') is not None
            and str(e.get('cod_cable') or '').strip().upper() != COD_GRUPO_SERIE)


def _orden(e):
    try:
        return (int(e.get('numero_etiqueta') or 0), int(e.get('sub_numero') or 0))
    except (TypeError, ValueError):
        return (0, 0)


def _num_cables(e):
    try:
        return int(e.get('num_cables') or 0)
    except (TypeError, ValueError):
        return 0


def _en_serie(e):
    return bool(str(e.get('grupo_serie') or '').strip())


def detectar_colisiones(etiquetas):
    """
    etiquetas: dicts con numero_etiqueta, sub_numero, cod_cable, elemento,
    num_cables (las filas de etiquetas_elementos).

    Devuelve [{'cod_cable', 'elemento', 'principal', 'reservas'}] solo para los
    grupos (cable, elemento) con más de una etiqueta, ordenados por la
    principal. La principal es la que está fuera de toda serie (la etiqueta
    suelta predomina); si no hay, la que lleva más cables (así se reetiqueta
    lo mínimo) y, a igualdad, la de número más bajo. Las etiquetas-cabecera
    de serie (GRUPO_SERIE) no son un paquete de cable y no cuentan.
    """
    grupos = {}
    for e in etiquetas:
        cod = str(e.get('cod_cable') or '').strip().upper()
        elem = str(e.get('elemento') or '').strip()
        if not cod or cod == COD_GRUPO_SERIE or not elem or va_en_mazo(e):
            continue    # un cable de mazo no lleva etiqueta propia: no ocupa reserva
        grupos.setdefault((cod, elem), []).append(e)

    colisiones = []
    for (cod, elem), miembros in grupos.items():
        if len(miembros) < 2:
            continue
        ordenados = sorted(miembros, key=lambda e: (1 if _en_serie(e) else 0, -_num_cables(e)) + _orden(e))
        principal = ordenados[0]
        reservas = sorted(ordenados[1:], key=_orden)
        colisiones.append({'cod_cable': cod, 'elemento': elem,
                           'principal': principal, 'reservas': reservas})
    colisiones.sort(key=lambda c: _orden(c['principal']))
    return colisiones


def _clave_seccion(sec):
    try:
        return (0, float(str(sec or '').replace(',', '.')), '')
    except ValueError:
        return (1, 0.0, str(sec or ''))


def mazos_de_serie(etiquetas):
    """Qué hay que juntar para cada etiqueta de serie en mazo.

    Devuelve [{'etiqueta', 'serie', 'seccion', 'num_cables', 'origenes'}], en el
    orden de la hoja. Cada origen es un paquete de la cortadora (cable,
    elemento) con los cables que hay que sacar de él; 'etiqueta_paquete' es la
    etiqueta nuestra que lleva ese paquete si también tiene cables sueltos
    (None: el paquete es solo de series y se reconoce por la etiqueta del
    cortador). Van por sección y elemento, el orden en que corta la máquina.
    """
    en_paquete = {}
    nombres = {}
    for e in etiquetas:
        cod = str(e.get('cod_cable') or '').strip().upper()
        elem = str(e.get('elemento') or '').strip()
        if cod == COD_GRUPO_SERIE:
            nombres[int(e.get('numero_etiqueta') or 0)] = str(e.get('grupo_serie') or elem)
        elif cod and elem and not va_en_mazo(e):
            # Si el paquete tuviera dos etiquetas (reserva), la principal es la que lleva.
            en_paquete.setdefault((cod, elem), []).append(e)
    principal = {}
    for c in detectar_colisiones([x for v in en_paquete.values() for x in v]):
        principal[(c['cod_cable'], c['elemento'])] = etiqueta_de(c['principal'])
    for clave, filas in en_paquete.items():
        principal.setdefault(clave, etiqueta_de(filas[0]))

    mazos = {}
    for e in etiquetas:
        if not va_en_mazo(e):
            continue
        cod = str(e.get('cod_cable') or '').strip().upper()
        elem = str(e.get('elemento') or '').strip()
        clave = (int(e.get('numero_etiqueta') or 0), sub_impreso(e))
        m = mazos.setdefault(clave, {
            'etiqueta': etiqueta_de(e),
            'serie': str(e.get('grupo_serie') or '').strip(),
            'seccion': str(e.get('seccion') or '') if clave[1] else '',
            'num_cables': 0,
            'origenes': [],
        })
        m['num_cables'] += _num_cables(e)
        m['origenes'].append({
            'cod_cable': cod, 'elemento': elem,
            'seccion': str(e.get('seccion') or ''),
            'num_cables': _num_cables(e),
            'etiqueta_paquete': principal.get((cod, elem)),
        })
    salida = []
    for clave in sorted(mazos):
        m = mazos[clave]
        m['serie'] = nombres.get(clave[0], m['serie'])
        m['origenes'].sort(key=lambda o: (_clave_seccion(o['seccion']), o['elemento'], o['cod_cable']))
        salida.append(m)
    return salida
