"""
Rutas de la herramienta enviada a calibración y su sustituta (la lógica está en
app/calibracion.py). Las usa engastado desde el aviso de inspección, y enviar
y anotar la sustituta también Admin → Máquinas ('desde': 'admin').

Enviar y registrar la sustituta lo puede hacer cualquier operario. Devolver la
original pide pasarla por el lector de SU puesto. Solo si ese lector no está
disponible se elige otro, y desde ese momento hay unos segundos para pasarla
(SEGUNDOS_ESPERA_LECTOR): una lectura de antes, o de un lector que no se ha
elegido, no vale, aunque sea de esa máquina. Sin ningún lector, la confirma un
supervisor con su usuario y clave.
"""
from datetime import datetime, timedelta

from flask import jsonify, request, session

from app import calibracion
from app.auth import administrador_actual, verificar_credenciales_personales
from app.routes.base import bp, db, error_interno, operario_puede
from app.routes.maquinas_rfid import _lecturas_file, lecturas_del_puesto
from app.estado_json import cargar as _json_cargar

PERMISO_SUPERVISOR = 'ensayos_supervisor'   # el mismo supervisor que ensayos y embalaje


def _rechazo(err):
    return jsonify(err.como_json()), err.status


def _datos():
    datos = request.get_json(silent=True) or {}
    operario = (datos.get('operario') or '').strip()
    if not operario and datos.get('desde') == 'admin':
        # Admin → Máquinas (cuando lo pide Calidad): firma el administrador.
        admin = administrador_actual()
        operario = admin['nombre'] if admin else ''
    operario = (operario or session.get('operario_actual') or '')[:80]
    return datos, operario, (datos.get('puesto_id') or '').strip()[:80] or None


def _lectores_vivos():
    """{puesto_id: nombre del puesto} de los lectores que contestan ahora."""
    from app.routes.pick_to_light import _placa_en_contacto
    from app.routes.sistema import _rfid_load_devices
    vivos = {}
    for device_id, dev in (_rfid_load_devices() or {}).items():
        if dev.get('puesto_id') and _placa_en_contacto(device_id):
            vivos[dev['puesto_id']] = dev.get('puesto_nombre') or dev['puesto_id']
    return vivos


def _lectura_valida(maquina_id, lector, since):
    """La máquina ha pasado por el lector de ese puesto después de 'since' y hace
    menos de SEGUNDOS_LECTURA_DEVOLUCION."""
    if not lector:
        return False
    limite = (datetime.now() - timedelta(seconds=calibracion.SEGUNDOS_LECTURA_DEVOLUCION)).isoformat()
    # Cualquiera de las lecturas recientes del puesto, no solo la última: con
    # dos operarios en el mismo PC la del otro puede llegar justo detrás.
    for lectura in lecturas_del_puesto(_json_cargar(_lecturas_file(), {}), lector):
        ts = lectura.get('ts') or ''
        if lectura.get('maquina_id') == maquina_id and ts >= limite and (not since or ts > since):
            return True
    return False


@bp.route('/api/maquinas/calibracion/lectores', methods=['GET'])
def api_calibracion_lectores():
    """Para devolver la original: si el lector del puesto contesta, ese y nada
    más; si no, los otros que contestan, para elegir uno."""
    puesto_id = (request.args.get('puesto_id') or '').strip()
    try:
        vivos = _lectores_vivos()
        return jsonify({
            'success': True,
            'ahora': datetime.now().isoformat(),
            'segundos': calibracion.SEGUNDOS_ESPERA_LECTOR,
            'propio': puesto_id if puesto_id in vivos else None,
            'otros': [] if puesto_id in vivos else
                     [{'puesto_id': p, 'nombre': n} for p, n in sorted(vivos.items(), key=lambda x: x[1])],
        })
    except Exception as e:
        return error_interno(e)


@bp.route('/api/maquinas/<maquina_id>/calibracion/enviar', methods=['POST'])
def api_calibracion_enviar(maquina_id):
    datos, operario, puesto_id = _datos()
    try:
        with db.engine.begin() as conn:
            calibracion.enviar(conn, maquina_id, operario, puesto_id)
            res = calibracion.situacion(conn, maquina_id)
        return jsonify({'success': True, **res})
    except calibracion.CalibracionError as err:
        return _rechazo(err)
    except Exception as e:
        return error_interno(e)


@bp.route('/api/maquinas/<maquina_id>/calibracion/sustituta', methods=['POST'])
def api_calibracion_sustituta(maquina_id):
    datos, operario, puesto_id = _datos()
    try:
        with db.engine.begin() as conn:
            calibracion.registrar_sustituta(conn, maquina_id, datos.get('numero'),
                                            datos.get('valida_hasta'), operario, puesto_id)
            res = calibracion.situacion(conn, maquina_id)
        return jsonify({'success': True, **res})
    except calibracion.CalibracionError as err:
        return _rechazo(err)
    except Exception as e:
        return error_interno(e)


@bp.route('/api/maquinas/<maquina_id>/calibracion/lectura', methods=['GET'])
def api_calibracion_lectura(maquina_id):
    """Lo que sondea engastado mientras espera la original en el lector elegido."""
    try:
        lector = (request.args.get('lector') or '').strip()
        since = (request.args.get('since') or '').strip()
        return jsonify({'success': True, 'leida': bool(since) and _lectura_valida(maquina_id, lector, since)})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/maquinas/<maquina_id>/calibracion/devolver', methods=['POST'])
def api_calibracion_devolver(maquina_id):
    """La original ha vuelto. Con usuario y clave la confirma un supervisor; sin
    ellos, tiene que haber pasado hace nada por el lector elegido ('lector', el
    puesto del lector, y 'since', desde cuándo se espera). Si el lector del
    puesto contesta, solo vale ese."""
    datos, operario, puesto_id = _datos()
    lector = (datos.get('lector') or '').strip()
    since = (datos.get('since') or '').strip()
    try:
        supervisor = None
        if (datos.get('usuario') or '').strip():
            op = verificar_credenciales_personales(datos['usuario'].strip(), datos.get('clave') or '')
            if not op:
                raise calibracion.CalibracionError('Usuario o clave incorrectos',
                                                   'Revisa la clave personal del supervisor', 403)
            if not operario_puede(op['nombre'], PERMISO_SUPERVISOR):
                raise calibracion.CalibracionError(f"{op['nombre']} no tiene permiso de supervisor",
                                                   'Admin → Operarios → Módulos permitidos', 403)
            supervisor, via = op['nombre'], 'supervisor'
        else:
            if puesto_id and lector != puesto_id and puesto_id in _lectores_vivos():
                raise calibracion.CalibracionError(
                    'El lector de este puesto funciona: la original se pasa por ese',
                    'Pásala por el lector de tu puesto', 409)
            if not _lectura_valida(maquina_id, lector, since):
                raise calibracion.CalibracionError(
                    'No consta que la herramienta original haya pasado por el lector elegido',
                    'Pásala por el lector cuando lo pida la pantalla, o que lo confirme un supervisor', 403)
            via = 'rfid'
        with db.engine.begin() as conn:
            calibracion.devolver(conn, maquina_id, datos.get('inspeccion'), operario, via,
                                 supervisor=supervisor, puesto_id=puesto_id)
            res = calibracion.situacion(conn, maquina_id)
        return jsonify({'success': True, **res})
    except calibracion.CalibracionError as err:
        return _rechazo(err)
    except Exception as e:
        return error_interno(e)
