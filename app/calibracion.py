"""
Herramientas enviadas a calibración y la sustituta que se usa mientras tanto.

Cuando la inspección está a punto de caducar (o ya ha caducado), el operario
pulsa «Enviada a calibración» en el aviso de engastado. Desde ese momento:

  - Sin sustituta la máquina no se puede usar: no hay con qué engastar.
  - Con sustituta se engasta con ella. La sustituta viene de otra nave y no
    tiene etiqueta NFC: cada vez que se elige la máquina se pide confirmar en
    pantalla que se está usando esa, y el report lo dice. Su matrícula es
    siempre PREFIJO_SUSTITUTA + número; se anota solo el número y el mes de
    su calibración, que avisa y caduca igual que la inspección de la original.
  - Al volver la original se pasa por el lector del puesto. Solo si ese no
    contesta se elige otro, con unos segundos para pasarla; sin ninguno, la
    confirma un supervisor con su usuario y clave. Se anota el mes nuevo de
    inspección y la máquina vuelve a la normalidad.

Cambiar de herramienta invalida el ensayo de tracción vigente (si la máquina
lo tiene configurado): engasta otra herramienta, hay que ensayarla.

maquinas_calibracion es un registro de auditoría, como ensayos_traccion: solo se
añaden filas, y nombres y matrículas van copiados. maquinas.calibracion_envio_id
apunta al envío abierto (NULL = la máquina está en casa).
"""
import re
import uuid
from datetime import datetime

from sqlalchemy import text

from app import inspeccion

PREFIJO_SUSTITUTA = 'mrkTENCRIM'

# Devolver la original: desde que la pantalla pide pasarla hay estos segundos
# para hacerlo. Y la lectura vale como «ha vuelto» solo un rato corto, para que
# una de antes, o de otro operario en otro puesto, no cuente.
SEGUNDOS_ESPERA_LECTOR = 30
SEGUNDOS_LECTURA_DEVOLUCION = 120

TIPOS = ('enviada', 'sustituta', 'devuelta')

SQL_MIGRACION = """
    CREATE TABLE IF NOT EXISTS maquinas_calibracion (
        id                     TEXT PRIMARY KEY,
        tipo                   TEXT NOT NULL CHECK (tipo IN ('enviada', 'sustituta', 'devuelta')),
        fecha                  TEXT NOT NULL,
        maquina_id             TEXT NOT NULL,
        maquina_nombre         TEXT,
        maquina_matricula      TEXT,
        -- sustituta y devuelta: el envío (fila 'enviada') al que pertenecen
        envio_id               TEXT,
        -- enviada: hasta cuándo valía la inspección de la original al irse
        inspeccion_hasta       TEXT,
        sustituta_matricula    TEXT,
        sustituta_valida_hasta TEXT,
        -- devuelta: el mes nuevo de inspección de la original
        inspeccion_nueva       TEXT,
        -- devuelta: 'rfid' (leída por un lector) o 'supervisor'
        via                    TEXT,
        supervisor             TEXT,
        operario               TEXT,
        puesto_id              TEXT,
        comentario             TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_calibracion_maquina ON maquinas_calibracion(maquina_id, fecha);
    CREATE INDEX IF NOT EXISTS idx_calibracion_envio ON maquinas_calibracion(envio_id);

    CREATE TRIGGER IF NOT EXISTS maquinas_calibracion_sin_update
    BEFORE UPDATE ON maquinas_calibracion
    BEGIN SELECT RAISE(ABORT, 'maquinas_calibracion es un registro de auditoria: no se modifica'); END;

    CREATE TRIGGER IF NOT EXISTS maquinas_calibracion_sin_delete
    BEFORE DELETE ON maquinas_calibracion
    BEGIN SELECT RAISE(ABORT, 'maquinas_calibracion es un registro de auditoria: no se borra'); END;
"""


def migrar(cur):
    cur.execute("PRAGMA table_info(maquinas)")
    cols = {row[1] for row in cur.fetchall()}
    if cols and 'calibracion_envio_id' not in cols:
        cur.execute("ALTER TABLE maquinas ADD COLUMN calibracion_envio_id TEXT")
    cur.executescript(SQL_MIGRACION)


class CalibracionError(Exception):
    """Rechazo con motivo (qué pasa) y consejo (qué hacer), como los de tarjeta."""

    def __init__(self, motivo, consejo='', status=409):
        super().__init__(motivo)
        self.motivo = motivo
        self.consejo = consejo
        self.status = status

    def como_json(self):
        return {'success': False, 'message': self.motivo,
                'motivo': self.motivo, 'consejo': self.consejo}


def _ahora_txt():
    from app.ensayos import ahora_local
    return ahora_local().strftime('%Y-%m-%d %H:%M:%S')


def _fecha_es(fecha):
    try:
        return datetime.strptime(fecha[:10], '%Y-%m-%d').strftime('%d/%m/%Y')
    except (TypeError, ValueError):
        return fecha or ''


def _texto_mes(mes):
    anio, m = mes.split('-')
    return f'{inspeccion.MESES[int(m) - 1]} de {anio}'


def _maquina(conn, maquina_id):
    fila = conn.execute(text(
        "SELECT id, nombre, matricula, puesto_id, ensayo_frecuencia, calibracion_envio_id "
        "FROM maquinas WHERE id = :id AND activo = 1"), {'id': maquina_id}).mappings().first()
    return dict(fila) if fila else None


def _insertar(conn, **campos):
    campos.setdefault('id', uuid.uuid4().hex)
    campos.setdefault('fecha', _ahora_txt())
    columnas = ', '.join(campos)
    valores = ', '.join(f':{c}' for c in campos)
    conn.execute(text(f"INSERT INTO maquinas_calibracion ({columnas}) VALUES ({valores})"), campos)
    return campos


def envio_abierto(conn, maquina):
    if not maquina or not maquina.get('calibracion_envio_id'):
        return None
    fila = conn.execute(text("SELECT * FROM maquinas_calibracion WHERE id = :id"),
                        {'id': maquina['calibracion_envio_id']}).mappings().first()
    return dict(fila) if fila else None


def sustituta_actual(conn, envio_id):
    """La última sustituta registrada en ese envío (se puede cambiar por otra)."""
    fila = conn.execute(text("""
        SELECT * FROM maquinas_calibracion
        WHERE envio_id = :e AND tipo = 'sustituta'
        ORDER BY fecha DESC, rowid DESC LIMIT 1
    """), {'e': envio_id}).mappings().first()
    return dict(fila) if fila else None


# ==================== SITUACIÓN: lo que pregunta engastado ====================

def situacion(conn, maquina_id, hoy=None):
    """La inspección de la máquina, o su envío a calibración si está fuera.

    Mismos campos que inspeccion.calcular (estado, bloquea, motivo, consejo...)
    y además 'calibracion': None si la máquina está en casa, o el envío con su
    sustituta. Estados nuevos: 'en_calibracion' (sin sustituta, bloquea),
    'sustituta', 'sustituta_aviso' y 'sustituta_caducada' (bloquea).
    """
    maquina = _maquina(conn, maquina_id)
    envio = envio_abierto(conn, maquina)
    if not envio:
        res = inspeccion.estado_maquina(conn, maquina_id, hoy)
        res['calibracion'] = None
        return res

    sust = sustituta_actual(conn, envio['id'])
    res = {'hasta': None, 'dias': None, 'calibracion': {
        'envio_id': envio['id'], 'enviada': envio['fecha'], 'enviada_por': envio['operario'],
        'sustituta': ({'matricula': sust['sustituta_matricula'],
                       'valida_hasta': sust['sustituta_valida_hasta']} if sust else None),
    }}
    if not sust:
        res.update(estado='en_calibracion', bloquea=True,
                   motivo=f"Esta máquina está en calibración desde el {_fecha_es(envio['fecha'])} "
                          f"y no tiene herramienta sustituta",
                   consejo='Registra la sustituta (su número y su fecha de calibración) '
                           'o elige otra máquina.')
        return res

    cal = inspeccion.calcular(sust['sustituta_valida_hasta'], hoy)
    matricula, texto = sust['sustituta_matricula'], _texto_mes(sust['sustituta_valida_hasta'])
    res.update(hasta=cal['hasta'], dias=cal['dias'])
    if cal['estado'] == 'caducada':
        res.update(estado='sustituta_caducada', bloquea=True,
                   motivo=f'La calibración de la sustituta {matricula} valía hasta {texto} y ha caducado',
                   consejo='Registra otra sustituta o devuelve la herramienta original.')
    elif cal['estado'] == 'aviso':
        dias = cal['dias']
        cuando = 'hoy' if dias == 0 else ('mañana' if dias == 1 else f'en {dias} días')
        res.update(estado='sustituta_aviso', bloquea=False,
                   motivo=f'La calibración de la sustituta {matricula} vale hasta {texto}: caduca {cuando}',
                   consejo=inspeccion.CONSEJO_AVISO)
    else:
        res.update(estado='sustituta', bloquea=False, motivo=None, consejo=None)
    return res


# ==================== ACCIONES ====================

def _invalidar_ensayo(conn, maquina, operario, comentario):
    from app import ensayos
    if maquina.get('ensayo_frecuencia') in ensayos.FRECUENCIAS:
        ensayos.registrar_regulacion(conn, maquina['id'], operario, comentario,
                                     motivo='cambio_herramienta')


def _validar_mes(crudo, que):
    try:
        mes = datetime.strptime(str(crudo or '').strip(), '%Y-%m').strftime('%Y-%m')
    except ValueError:
        raise CalibracionError(f'Falta el mes de {que} o no es correcto',
                               'Elige el mes que marca la etiqueta (AAAA-MM)', 400)
    if inspeccion.calcular(mes)['bloquea']:
        raise CalibracionError(f'Ese mes de {que} ya ha pasado ({_texto_mes(mes)})',
                               'Revisa la etiqueta: tiene que ser este mes o uno posterior', 400)
    return mes


def enviar(conn, maquina_id, operario, puesto_id=None):
    maquina = _maquina(conn, maquina_id)
    if not maquina:
        raise CalibracionError('Máquina no encontrada', '', 404)
    if maquina['calibracion_envio_id']:
        raise CalibracionError('Esta máquina ya consta como enviada a calibración',
                               'Registra la sustituta o, si ya ha vuelto, devuélvela')
    hasta = conn.execute(text("SELECT inspeccion_valida_hasta FROM maquinas WHERE id = :id"),
                         {'id': maquina_id}).scalar()
    fila = _insertar(conn, tipo='enviada', maquina_id=maquina['id'],
                     maquina_nombre=maquina['nombre'], maquina_matricula=maquina['matricula'],
                     inspeccion_hasta=hasta, operario=operario or '(sin identificar)',
                     puesto_id=puesto_id or None)
    conn.execute(text("UPDATE maquinas SET calibracion_envio_id = :e, updated_at = datetime('now') "
                      "WHERE id = :id"), {'e': fila['id'], 'id': maquina['id']})
    return fila


def matricula_sustituta(numero):
    """'1234' -> 'mrkTENCRIM1234'. Solo cifras: el prefijo es siempre el mismo."""
    numero = re.sub(r'\s+', '', str(numero or ''))
    if numero.upper().startswith(PREFIJO_SUSTITUTA.upper()):
        numero = numero[len(PREFIJO_SUSTITUTA):]
    if not re.fullmatch(r'\d{1,12}', numero):
        raise CalibracionError('El número de la sustituta solo lleva cifras',
                               f'Escribe solo los números que van detrás de {PREFIJO_SUSTITUTA}', 400)
    return PREFIJO_SUSTITUTA + numero


def registrar_sustituta(conn, maquina_id, numero, valida_hasta, operario, puesto_id=None):
    maquina = _maquina(conn, maquina_id)
    if not maquina:
        raise CalibracionError('Máquina no encontrada', '', 404)
    envio = envio_abierto(conn, maquina)
    if not envio:
        raise CalibracionError('Esta máquina no está enviada a calibración',
                               'Primero hay que marcarla como enviada')
    matricula = matricula_sustituta(numero)
    mes = _validar_mes(valida_hasta, 'calibración')

    propia = conn.execute(text(
        "SELECT nombre FROM maquinas WHERE UPPER(matricula) = UPPER(:m) AND activo = 1"),
        {'m': matricula}).scalar()
    if propia:
        raise CalibracionError(f'La matrícula {matricula} es la de la máquina "{propia}"',
                               'Revisa el número de la sustituta')
    for otra in conn.execute(text(
            "SELECT id, nombre, calibracion_envio_id FROM maquinas "
            "WHERE calibracion_envio_id IS NOT NULL AND activo = 1 AND id != :id"),
            {'id': maquina['id']}).mappings():
        s = sustituta_actual(conn, otra['calibracion_envio_id'])
        if s and s['sustituta_matricula'].upper() == matricula.upper():
            raise CalibracionError(f'La sustituta {matricula} ya está sustituyendo a "{otra["nombre"]}"',
                                   'Una herramienta no puede estar en dos sitios: revisa el número')

    fila = _insertar(conn, tipo='sustituta', maquina_id=maquina['id'],
                     maquina_nombre=maquina['nombre'], maquina_matricula=maquina['matricula'],
                     envio_id=envio['id'], sustituta_matricula=matricula,
                     sustituta_valida_hasta=mes, operario=operario or '(sin identificar)',
                     puesto_id=puesto_id or None)
    _invalidar_ensayo(conn, maquina, operario,
                      f'Herramienta sustituta {matricula} (la original está en calibración)')
    return fila


def devolver(conn, maquina_id, inspeccion_nueva, operario, via, supervisor=None, puesto_id=None):
    """La original ha vuelto. 'via' es 'rfid' o 'supervisor': la comprobación de
    la lectura o de la clave la hace la ruta antes de llamar aquí."""
    maquina = _maquina(conn, maquina_id)
    if not maquina:
        raise CalibracionError('Máquina no encontrada', '', 404)
    envio = envio_abierto(conn, maquina)
    if not envio:
        raise CalibracionError('Esta máquina no está enviada a calibración', '')
    mes = _validar_mes(inspeccion_nueva, 'inspección')
    fila = _insertar(conn, tipo='devuelta', maquina_id=maquina['id'],
                     maquina_nombre=maquina['nombre'], maquina_matricula=maquina['matricula'],
                     envio_id=envio['id'], inspeccion_nueva=mes, via=via,
                     supervisor=supervisor or None, operario=operario or '(sin identificar)',
                     puesto_id=puesto_id or None)
    conn.execute(text("""
        UPDATE maquinas SET calibracion_envio_id = NULL, inspeccion_valida_hasta = :mes,
                            updated_at = datetime('now')
        WHERE id = :id
    """), {'mes': mes, 'id': maquina['id']})
    # Solo si se llegó a engastar con una sustituta ha cambiado la herramienta.
    if sustituta_actual(conn, envio['id']):
        _invalidar_ensayo(conn, maquina, operario, 'Vuelve la herramienta original de calibración')
    return fila


def para_registro(conn, maquina_id):
    """Matrícula de la sustituta con la que se engasta ahora, o None. Para el report."""
    maquina = _maquina(conn, maquina_id)
    envio = envio_abierto(conn, maquina)
    if not envio:
        return None
    sust = sustituta_actual(conn, envio['id'])
    return sust['sustituta_matricula'] if sust else None
