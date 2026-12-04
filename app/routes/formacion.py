"""Tutoriales guiados y registro de formación (ver app/formacion.py).

El operario termina un tutorial -> POST /api/formacion/completar. El informe
para enseñar o imprimir está en Admin -> Operarios -> «Formación».
"""
from flask import jsonify, render_template, request, session
from sqlalchemy import text

from app import formacion
from app.auth import requiere_pin_admin
from app.routes.base import bp, db, error_interno


@bp.route('/api/formacion/tutoriales', methods=['GET'])
def api_formacion_tutoriales():
    return jsonify({'success': True, 'tutoriales': [
        {'id': t, **d} for t, d in formacion.TUTORIALES.items()]})


def _nombre_del_login(login_id):
    if not login_id:
        return None
    with db.engine.connect() as conn:
        fila = conn.execute(text(
            "SELECT operario_nombre FROM operario_logins WHERE id = :id"), {'id': login_id}).fetchone()
    return fila[0] if fila else None


@bp.route('/api/formacion/completar', methods=['POST'])
def api_formacion_completar():
    """Apunta que un operario ha terminado un tutorial.

    El operario sale del login de la pantalla (login_id) o de la sesión; el
    nombre a pelo solo si la pantalla no tiene ninguno de los dos."""
    datos = request.get_json(silent=True) or {}
    try:
        nombre = (_nombre_del_login(datos.get('login_id'))
                  or session.get('operario_actual')
                  or (datos.get('operario') or '').strip())
        if not nombre:
            return jsonify({'success': False, 'error': 'No hay operario identificado',
                            'consejo': 'Pasa la tarjeta antes de hacer el tutorial para que quede apuntado a tu nombre.'}), 400
        registro, error = formacion.registrar(nombre, datos.get('tutorial'),
                                              (datos.get('puesto') or '')[:80] or None)
        if error:
            return jsonify({'success': False, 'error': error}), 400
        return jsonify({'success': True, 'registro': registro})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/admin/formacion', methods=['GET'])
@requiere_pin_admin
def api_admin_formacion():
    try:
        return jsonify({'success': True, **formacion.informe()})
    except Exception as e:
        return error_interno(e)


@bp.route('/admin/formacion')
@requiere_pin_admin
def admin_formacion():
    """Informe imprimible: un operario por fila, un tutorial por columna."""
    return render_template('formacion-informe.html', **formacion.informe())
