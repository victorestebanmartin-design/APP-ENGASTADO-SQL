"""
Rutas de la herramienta enviada a calibración y su sustituta (la lógica está en
app/calibracion.py). Las usa engastado desde el aviso de inspección.

Enviar y registrar la sustituta lo puede hacer cualquier operario. Devolver la
original pide pasarla por un lector, el de cualquier puesto, o, si no hay
lector que valga, que la confirme un supervisor con su usuario y clave.
"""
from datetime import datetime, timedelta

from flask import jsonify, request, session

from app import calibracion
from app.auth import verificar_credenciales_personales
from app.routes.base import bp, db, error_interno, operario_puede
from app.routes.maquinas_rfid import _lecturas_file
from app.estado_json import cargar as _json_cargar

PERMISO_SUPERVISOR = 'ensayos_supervisor'   # el mismo supervisor que ensayos y embalaje


def _rechazo(err):
    return jsonify(err.como_json()), err.status


def _datos():
    datos = request.get_json(silent=True) or {}
    operario = ((datos.get('operario') or '').strip() or session.get('operario_actual') or '')[:80]
    return datos, operario, (datos.get('puesto_id') or '').strip()[:80] or None


def _ultima_lectura(maquina_id):
    """Hora (iso) de la última vez que la máquina pasó por cualquier lector."""
    lecturas = _json_cargar(_lecturas_file(), {}) or {}
    horas = [l.get('ts') or '' for l in lecturas.values()
             if isinstance(l, dict) and l.get('maquina_id') == maquina_id]
    return max(horas) if horas else None


def _leida_hace_poco(maquina_id):
    ts = _ultima_lectura(maquina_id)
    limite = (datetime.now() - timedelta(minutes=calibracion.MINUTOS_LECTURA_DEVOLUCION)).isoformat()
    return bool(ts and ts >= limite)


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
    """Lo que sondea engastado mientras espera la original: ¿ha pasado por algún
    lector después de 'since'? Cualquier lector vale, no solo el del puesto."""
    try:
        since = (request.args.get('since') or '').strip()
        ts = _ultima_lectura(maquina_id)
        return jsonify({'success': True, 'ahora': datetime.now().isoformat(),
                        'leida': bool(ts and since and ts > since)})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/maquinas/<maquina_id>/calibracion/devolver', methods=['POST'])
def api_calibracion_devolver(maquina_id):
    """La original ha vuelto. Con usuario y clave la confirma un supervisor; sin
    ellos, tiene que haber pasado por un lector hace poco."""
    datos, operario, puesto_id = _datos()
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
        elif _leida_hace_poco(maquina_id):
            via = 'rfid'
        else:
            raise calibracion.CalibracionError(
                'No consta que la herramienta original haya pasado por un lector',
                'Pásala por el lector de este puesto o de otro, o que lo confirme un supervisor', 403)
        with db.engine.begin() as conn:
            calibracion.devolver(conn, maquina_id, datos.get('inspeccion'), operario, via,
                                 supervisor=supervisor, puesto_id=puesto_id)
            res = calibracion.situacion(conn, maquina_id)
        return jsonify({'success': True, **res})
    except calibracion.CalibracionError as err:
        return _rechazo(err)
    except Exception as e:
        return error_interno(e)
