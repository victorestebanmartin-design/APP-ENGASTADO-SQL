"""Rutas del acceso privado a PythonAnywhere (lógica en app/acceso_paw.py).

* Públicas (solo en PAW): ``/acceso`` y ``/api/acceso-paw/publico/*``.
* Admin: ``/admin/accesos-paw`` y ``/api/acceso-paw/admin``. En PAW actúan
  sobre su fichero; en planta van a PAW por el token de despliegue, así las
  solicitudes se contestan desde cualquiera de las dos.
* Internas (solo PAW, con token): ``/api/internal/acceso-paw``.
"""
import json
from urllib.error import HTTPError, URLError

from flask import current_app, jsonify, render_template, request

from app import acceso_paw as _acceso
from app.auth import administrador_actual, requiere_pin_admin
from app.routes.base import bp, error_interno
from app.routes.mangueras_propuestas import _json_peticion

_NO_ES_PAW = 'Solo en la web de PythonAnywhere.'


def _no_activo():
    return jsonify(success=False, error=_NO_ES_PAW), 404


# ── Público ─────────────────────────────────────────────────────────────────

@bp.route('/acceso')
def acceso_paw():
    if not _acceso.activo():
        from flask import redirect, url_for
        return redirect(url_for('main.home'))
    siguiente = request.args.get('next') or '/'
    if not siguiente.startswith('/') or siguiente.startswith('//'):
        siguiente = '/'
    return render_template('acceso-paw.html', siguiente=siguiente)


@bp.route('/api/acceso-paw/publico/solicitar', methods=['POST'])
def acceso_paw_solicitar():
    if not _acceso.activo():
        return _no_activo()
    try:
        return _acceso.solicitar(_json_peticion())
    except PermissionError as e:
        return jsonify(success=False, error=str(e)), 403
    except ValueError as e:
        return jsonify(success=False, error=str(e)), 400


@bp.route('/api/acceso-paw/publico/estado')
def acceso_paw_estado():
    if not _acceso.activo():
        return _no_activo()
    return _acceso.estado_solicitud()


@bp.route('/api/acceso-paw/publico/codigo', methods=['POST'])
def acceso_paw_codigo():
    if not _acceso.activo():
        return _no_activo()
    try:
        return _acceso.entrar_con_codigo(_json_peticion())
    except PermissionError as e:
        return jsonify(success=False, error=str(e)), 403
    except ValueError as e:
        return jsonify(success=False, error=str(e)), 400


# ── Administración ──────────────────────────────────────────────────────────

def _a_paw(ruta, cuerpo=None):
    """Planta: pide a PAW. Devuelve (respuesta JSON, código)."""
    from app.buzon_paw import _base_paw, _peticion
    if not _base_paw(current_app):
        return jsonify(success=False, error='Este servidor no tiene configurada la web de '
                       'PythonAnywhere (PA_DOMAIN o ESPEJO_PAW_URL en el .env).'), 400
    try:
        return jsonify(_peticion(current_app, ruta, cuerpo)), 200
    except HTTPError as e:
        try:
            datos = json.loads(e.read().decode('utf-8', 'replace'))
        except ValueError:
            datos = {}
        mensaje = datos.get('error') or datos.get('message') or f'PythonAnywhere ha respondido {e.code}.'
        if e.code == 401:
            mensaje = 'PythonAnywhere no acepta el token: DEPLOY_SECRET no coincide con el suyo.'
        return jsonify(success=False, error=mensaje), (400 if e.code == 400 else 502)
    except (URLError, OSError, ValueError) as e:
        return jsonify(success=False, error=f'No se llega a PythonAnywhere ({getattr(e, "reason", e)}).'), 502


@bp.route('/admin/accesos-paw')
@requiere_pin_admin
def admin_accesos_paw():
    return render_template('accesos-paw.html', en_paw=_acceso.activo())


@bp.route('/api/acceso-paw/admin', methods=['GET'])
@requiere_pin_admin
def api_acceso_paw_admin():
    if _acceso.activo():
        return jsonify(success=True, en_paw=True, **_acceso.resumen())
    respuesta, codigo = _a_paw('/api/internal/acceso-paw')
    if codigo == 200:
        datos = respuesta.get_json()
        datos['en_paw'] = False
        return jsonify(datos)
    return respuesta, codigo


@bp.route('/api/acceso-paw/admin', methods=['POST'])
@requiere_pin_admin
def api_acceso_paw_admin_accion():
    try:
        datos = _json_peticion()
        if _acceso.activo():
            admin = administrador_actual()
            por = admin['nombre'] if admin else 'PIN de Administración'
            return jsonify(success=True, **_acceso.accion(datos, por))
        # Desde planta no viaja ningún nombre a PAW
        return _a_paw('/api/internal/acceso-paw', dict(datos, por='Admin de planta'))
    except PermissionError as e:
        return jsonify(success=False, error=str(e)), 403
    except ValueError as e:
        return jsonify(success=False, error=str(e)), 400
    except Exception as e:
        return error_interno(e, 'Error al gestionar el acceso a PythonAnywhere')


@bp.route('/api/acceso-paw/pendientes')
@requiere_pin_admin
def api_acceso_paw_pendientes():
    """Contador del menú de Admin."""
    if _acceso.activo():
        return jsonify(success=True, pendientes=_acceso.contar_pendientes())
    from app.buzon_paw import FICHERO_ESTADO, _ruta
    from app.estado_json import cargar
    estado = cargar(_ruta(current_app, FICHERO_ESTADO), {})
    return jsonify(success=True, pendientes=int(estado.get('solicitudes_acceso') or 0))


# ── Internas (PAW, con token): lo que pide el Admin de planta ──────────────

@bp.route('/api/internal/acceso-paw', methods=['GET', 'POST'])
def interna_acceso_paw():
    from app.routes.sistema import _token_receptor_valido
    rechazo = _token_receptor_valido()
    if rechazo:
        return rechazo
    if request.method == 'GET':
        return jsonify(success=True, **_acceso.resumen())
    datos = request.get_json(silent=True)
    if not isinstance(datos, dict):
        return jsonify(success=False, error='Se requiere JSON.'), 400
    try:
        return jsonify(success=True, **_acceso.accion(datos, datos.get('por') or 'Admin de planta'))
    except ValueError as e:
        return jsonify(success=False, error=str(e)), 400
