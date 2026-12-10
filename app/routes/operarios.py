"""
Operarios (identificación controlada).
"""
from flask import render_template, request, jsonify, current_app, redirect, url_for, send_file, session
import io
import zipfile as _zipfile
from werkzeug.utils import secure_filename
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
import os
import json
import re
import subprocess
import sys
import time
import hmac
import hashlib
import threading
import traceback
from datetime import datetime, timedelta
import pandas as pd

from repositories.proyecto_repository import ProyectoRepository
from repositories.orden_repository import OrdenRepository
from repositories.codigo_corte_repository import CodigoCorteRepository
from repositories.bono_repository import BonoRepository, CarroRepository
from repositories.puesto_repository import PuestoRepository
from repositories.maquina_repository import MaquinaRepository
from repositories.sesion_trabajo_repository import SesionTrabajoRepository
from app.excel_manager import ExcelManager
from app.auth import (
    requiere_pin_admin,
    gate_operario_activo,
    proteccion_activa,
    sesion_admin_valida,
    marcar_sesion_admin,
    cerrar_sesion_admin,
)
from app.routes.base import (
    bp, db, error_interno, allowed_file, _ruta_upload_segura,
    _ahora_iso, _detectar_hoja, _es_error_nombre_bono_duplicado,
)
from app.estado_json import cargar as _json_cargar, guardar as _json_guardar, actualizar as _json_actualizar


# ==================== OPERARIOS ====================

@bp.route('/api/modulos', methods=['GET'])
def api_modulos_get():
    """Lista de módulos de la app (MODULOS_APP), para las casillas de
    permisos en Admin -> Operarios. Fuente única de verdad: app/routes/base.py."""
    from app.routes.base import MODULOS_APP, MODULOS_SOLO_EXPLICITOS
    # 'explicito': no lo tiene un operario sin permisos guardados (NULL); la
    # tabla de Admin lo usa para pintar bien sus casillas.
    return jsonify({'success': True, 'modulos': [
        {'slug': slug, 'label': info['label'], 'explicito': slug in MODULOS_SOLO_EXPLICITOS}
        for slug, info in MODULOS_APP.items()
    ]})


def _operario_por_tag(conn, tag_uid):
    """Operario activo asociado a esa tarjeta NFC, o None."""
    return conn.execute(text(
        "SELECT id, nombre FROM operarios WHERE tag_uid = :t AND activo = 1"
    ), {'t': tag_uid}).fetchone()


def _maquina_por_tag(conn, tag_uid):
    """Máquina activa con esa etiqueta RFID (ver maquinas_rfid.py), o None."""
    return conn.execute(text(
        "SELECT id, nombre, matricula FROM maquinas WHERE tag_uid = :t AND activo = 1"
    ), {'t': tag_uid}).mappings().first()


def _captura_tag_expirada(fila, ahora=None):
    try:
        return datetime.fromisoformat(fila['expira_at']) <= (ahora or datetime.now())
    except (TypeError, ValueError):
        return True


def _captura_tag_resultado(conn, fila, estado, mensaje, uid=None):
    conn.execute(text("""
        UPDATE operario_tag_capturas
        SET estado = :estado, mensaje = :mensaje, uid = :uid
        WHERE device_id = :device_id AND token = :token
    """), {'estado': estado, 'mensaje': mensaje, 'uid': uid,
          'device_id': fila['device_id'], 'token': fila['token']})


def _operario_tag_captura_para_device(device_id):
    """Devuelve la captura activa del lector y la cierra si ya no es válida."""
    with db.engine.begin() as conn:
        fila = conn.execute(text("""
            SELECT c.device_id, c.operario_id, c.token, c.estado, c.expira_at,
                   c.tipo, o.nombre, o.activo
            FROM operario_tag_capturas c
            LEFT JOIN operarios o ON o.id = c.operario_id
            WHERE c.device_id = :device_id
        """), {'device_id': device_id}).mappings().first()
        if not fila or fila['estado'] != 'armada':
            return None
        # Tarjeta de supervisor tras un ensayo NOK (app/routes/ensayos.py) o
        # etiqueta de máquina (maquinas_rfid.py): no se registra a nadie, así
        # que no hay operario que comprobar.
        sin_operario = {'supervisor_ensayo': 'SUPERVISOR', 'maquina': 'MAQUINA',
                        'operario_embalaje': 'EMBALAJE'}.get(fila['tipo'])
        if not sin_operario and (not fila['nombre'] or not fila['activo']):
            _captura_tag_resultado(conn, fila, 'error', 'El operario ya no está activo')
            return None
        if _captura_tag_expirada(fila):
            _captura_tag_resultado(conn, fila, 'caducada', 'La captura ha caducado')
            return None
        return {'token': fila['token'],
                'operario': sin_operario or fila['nombre'],
                'segundos': max(1, int((datetime.fromisoformat(fila['expira_at'])
                                        - datetime.now()).total_seconds()))}


@bp.route('/api/operarios/<op_id>/rfid/captura', methods=['POST'])
@requiere_pin_admin
def api_operario_rfid_captura_iniciar(op_id):
    """Arma en un lector online la captura NFC de un operario concreto."""
    datos = request.get_json(silent=True) or {}
    device_id = (datos.get('device_id') or '').strip().lower()[:64]
    if not device_id:
        return jsonify({'success': False, 'error': 'Selecciona un lector RFID'}), 400

    try:
        from app.routes.sistema import _rfid_load_devices
        lector = (_rfid_load_devices() or {}).get(device_id)
        from app.routes.sistema import _rfid_firmware_version
        version_requerida = _rfid_firmware_version()
        try:
            online = (datetime.now() - datetime.fromisoformat(lector.get('last_seen', ''))).total_seconds() < 90
        except (AttributeError, TypeError, ValueError):
            online = False
        if not online:
            return jsonify({'success': False, 'error': 'El lector no está conectado'}), 409
        if not version_requerida or lector.get('fw') != version_requerida:
            return jsonify({'success': False,
                            'error': 'Actualiza el firmware del lector antes de registrar tarjetas'}), 409

        import uuid
        token = uuid.uuid4().hex
        expira_at = (datetime.now() + timedelta(seconds=45)).isoformat()
        with db.engine.begin() as conn:
            op = conn.execute(text(
                "SELECT id FROM operarios WHERE id = :id AND activo = 1"
            ), {'id': op_id}).fetchone()
            if not op:
                return jsonify({'success': False, 'error': 'Operario no encontrado o inactivo'}), 404
            conn.execute(text("""
                INSERT INTO operario_tag_capturas
                    (device_id, operario_id, token, estado, uid, mensaje, expira_at)
                VALUES (:device_id, :operario_id, :token, 'armada', NULL, NULL, :expira_at)
                ON CONFLICT(device_id) DO UPDATE SET
                    operario_id = excluded.operario_id,
                    token = excluded.token,
                    estado = 'armada', uid = NULL, mensaje = NULL,
                    expira_at = excluded.expira_at,
                    tipo = 'registro', ref = NULL,
                    created_at = datetime('now')
            """), {'device_id': device_id, 'operario_id': op_id,
                  'token': token, 'expira_at': expira_at})
        return jsonify({'success': True, 'device_id': device_id, 'token': token,
                        'segundos': 45})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/operarios/<op_id>/rfid/captura/<token>', methods=['GET', 'DELETE'])
@requiere_pin_admin
def api_operario_rfid_captura_estado(op_id, token):
    """Consulta o cancela una captura temporal desde Admin."""
    try:
        with db.engine.begin() as conn:
            fila = conn.execute(text("""
                SELECT device_id, operario_id, token, estado, uid, mensaje, expira_at
                FROM operario_tag_capturas
                WHERE operario_id = :op_id AND token = :token
            """), {'op_id': op_id, 'token': token}).mappings().first()
            if not fila:
                return jsonify({'success': False, 'error': 'Captura no encontrada'}), 404
            estado = fila['estado']
            mensaje = fila['mensaje']
            if request.method == 'DELETE' and estado == 'armada':
                estado, mensaje = 'cancelada', 'Captura cancelada'
                _captura_tag_resultado(conn, fila, estado, mensaje)
            elif estado == 'armada' and _captura_tag_expirada(fila):
                estado, mensaje = 'caducada', 'Se agotó el tiempo para pasar la tarjeta'
                _captura_tag_resultado(conn, fila, estado, mensaje)
            return jsonify({'success': True, 'estado': estado, 'uid': fila['uid'],
                            'mensaje': mensaje, 'device_id': fila['device_id']})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/esp32/rfid/operario/captura', methods=['GET'])
def api_esp32_operario_captura_orden():
    """Orden de captura dirigida que sondea cada lector RFID."""
    device_id = (request.args.get('device_id') or '').strip().lower()[:64]
    if not device_id:
        return jsonify({'success': False, 'error': 'Falta device_id'}), 400
    try:
        return jsonify({'success': True,
                        'captura': _operario_tag_captura_para_device(device_id)})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/esp32/rfid/operario/captura', methods=['POST'])
def api_esp32_operario_captura_resultado():
    """Asigna el UID leído por el lector que tiene una captura armada."""
    datos = request.get_json(silent=True) or {}
    device_id = (datos.get('device_id') or '').strip().lower()[:64]
    token = (datos.get('token') or '').strip()[:64]
    try:
        from app.routes.puestos import normalizar_tag_uid
        uid = normalizar_tag_uid(datos.get('uid'))
        if not device_id or not token or not uid:
            return jsonify({'success': False, 'error': 'Datos de captura no válidos'}), 400
        with db.engine.begin() as conn:
            fila = conn.execute(text("""
                SELECT device_id, operario_id, token, estado, uid, mensaje, expira_at, tipo, ref
                FROM operario_tag_capturas
                WHERE device_id = :device_id AND token = :token
            """), {'device_id': device_id, 'token': token}).mappings().first()
            if not fila or fila['estado'] != 'armada':
                return jsonify({'success': False, 'error': 'La captura ya no está activa'}), 409
            if _captura_tag_expirada(fila):
                _captura_tag_resultado(conn, fila, 'caducada', 'La captura ha caducado')
                return jsonify({'success': False, 'error': 'La captura ha caducado'}), 409
            if fila['tipo'] == 'supervisor_ensayo':
                from app.routes.ensayos import resolver_tarjeta_supervisor
                respuesta, status = resolver_tarjeta_supervisor(conn, fila, uid)
                return jsonify(respuesta), status
            if fila['tipo'] == 'operario_embalaje':
                from app.routes.embalaje import resolver_tarjeta_operario
                respuesta, status = resolver_tarjeta_operario(conn, fila, uid)
                return jsonify(respuesta), status
            if fila['tipo'] == 'maquina':
                from app.routes.maquinas_rfid import resolver_captura_maquina
                respuesta, status = resolver_captura_maquina(conn, fila, uid)
                return jsonify(respuesta), status
            op = conn.execute(text(
                "SELECT id, nombre FROM operarios WHERE id = :id AND activo = 1"
            ), {'id': fila['operario_id']}).fetchone()
            if not op:
                _captura_tag_resultado(conn, fila, 'error', 'El operario ya no está activo')
                return jsonify({'success': False, 'error': 'El operario ya no está activo'}), 409
            ocupado = _operario_por_tag(conn, uid)
            if ocupado and ocupado[0] != fila['operario_id']:
                mensaje = f'Esa tarjeta ya está asignada a "{ocupado[1]}"'
                _captura_tag_resultado(conn, fila, 'error', mensaje, uid)
                return jsonify({'success': False, 'error': mensaje}), 409
            maquina = _maquina_por_tag(conn, uid)
            if maquina:
                mensaje = f'Esa etiqueta es de la máquina "{maquina["nombre"]}"'
                _captura_tag_resultado(conn, fila, 'error', mensaje, uid)
                return jsonify({'success': False, 'error': mensaje}), 409
            conn.execute(text(
                "UPDATE operarios SET tag_uid = :uid WHERE id = :id AND activo = 1"
            ), {'uid': uid, 'id': fila['operario_id']})
            _captura_tag_resultado(conn, fila, 'asignada', 'Tarjeta asignada', uid)
        return jsonify({'success': True, 'uid': uid, 'operario': op[1]})
    except IntegrityError:
        return jsonify({'success': False, 'error': 'Esa tarjeta ya está asignada a otro operario'}), 409
    except Exception as e:
        return error_interno(e)


@bp.route('/api/operarios', methods=['GET'])
def api_operarios_get():
    """Listar operarios activos"""
    try:
        with db.engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT id, nombre, activo, created_at, tag_uid, modulos_permitidos, "
                "clave_personal_hash IS NOT NULL, numero_empleado "
                "FROM operarios ORDER BY nombre"
            )).fetchall()
        return jsonify({'success': True, 'operarios': [
            {'id': r[0], 'nombre': r[1], 'activo': r[2], 'created_at': r[3], 'tag_uid': r[4],
             # null = todos los modulos; lista = justo esos (ver base.py:modulos_permitidos_de)
             'modulos_permitidos': json.loads(r[5]) if r[5] else None,
             'clave_personal_configurada': bool(r[6]),
             'numero_empleado': r[7]}
            for r in rows
        ]})
    except Exception as e:
        return error_interno(e)


def _normalizar_numero_empleado(crudo):
    """Devuelve (numero, error). Número vacío -> (None, None): el dato es opcional."""
    numero = str(crudo or '').strip().upper()
    if not numero:
        return None, None
    if not re.fullmatch(r'[A-Z0-9._/-]{1,20}', numero):
        return None, 'El número de empleado solo admite letras, números y . _ / - (hasta 20)'
    return numero, None


def _dueno_numero_empleado(conn, numero, op_id=None):
    """Nombre de OTRO operario que ya tiene ese número, o None."""
    fila = conn.execute(text(
        "SELECT id, nombre FROM operarios WHERE numero_empleado = :n"
    ), {'n': numero}).fetchone()
    return fila[1] if fila and fila[0] != op_id else None


NOMBRE_OPERARIO_MAX = 60


def _error_nombre_operario(nombre):
    """Motivo por el que ese nombre no vale, o None si vale.

    El nombre se pinta en muchas pantallas (Admin, login, report, placas): se
    rechaza aquí lo que no puede ser un nombre de persona, además de escaparlo
    al pintarlo, para que un nombre con HTML no llegue nunca a la BD."""
    if not nombre:
        return 'Nombre es obligatorio'
    if len(nombre) > NOMBRE_OPERARIO_MAX:
        return f'El nombre no puede pasar de {NOMBRE_OPERARIO_MAX} caracteres'
    if any(c in '<>' or ord(c) < 32 for c in nombre):
        return 'El nombre no puede llevar los símbolos < ni >'
    return None


# Alta, cambio y baja de operarios: solo desde Administración. Sin esto,
# cualquier equipo de la red podía cambiarle la tarjeta a otro operario (y
# firmar con ella) o dar de baja a toda la plantilla.
@bp.route('/api/operarios', methods=['POST'])
@requiere_pin_admin
def api_operarios_create():
    """Crear nuevo operario"""
    try:
        import uuid
        data = request.get_json(silent=True) or {}
        nombre = str(data.get('nombre') or '').strip()
        error_nombre = _error_nombre_operario(nombre)
        if error_nombre:
            return jsonify({'success': False, 'error': error_nombre}), 400
        numero, error = _normalizar_numero_empleado(data.get('numero_empleado'))
        if error:
            return jsonify({'success': False, 'error': error}), 400
        op_id = str(uuid.uuid4())[:8]
        with db.engine.connect() as conn:
            dueno = _dueno_numero_empleado(conn, numero) if numero else None
            if dueno:
                return jsonify({'success': False,
                                'error': f'Ese número de empleado ya es de "{dueno}"'}), 409
            conn.execute(text(
                "INSERT INTO operarios (id, nombre, numero_empleado) VALUES (:id, :nombre, :numero)"
            ), {'id': op_id, 'nombre': nombre, 'numero': numero})
            conn.commit()
        return jsonify({'success': True, 'operario': {'id': op_id, 'nombre': nombre, 'activo': 1,
                                                      'numero_empleado': numero}})
    except IntegrityError:
        return jsonify({'success': False, 'error': 'Ese número de empleado ya es de otro operario'}), 409
    except Exception as e:
        return error_interno(e)


@bp.route('/api/operarios/<op_id>', methods=['PUT'])
@requiere_pin_admin
def api_operarios_update(op_id):
    """Actualizar operario: nombre, su tarjeta NFC y/o sus módulos permitidos."""
    try:
        from app.routes.puestos import normalizar_tag_uid
        from app.routes.base import MODULOS_APP
        data = request.get_json() or {}

        # Tarjeta NFC del operario: UID en hex, o null/'' para quitarla.
        tag_uid, tocar_tag, limpiar_tag = None, False, False
        if 'tag_uid' in data:
            tocar_tag = True
            crudo = data.get('tag_uid')
            if crudo in (None, ''):
                limpiar_tag = True
            else:
                tag_uid = normalizar_tag_uid(crudo)
                if tag_uid is None:
                    return jsonify({'success': False,
                                    'error': 'El UID de la tarjeta no es válido '
                                             '(se espera hexadecimal, de 4 a 10 bytes)'}), 400

        # Módulos permitidos: lista de slugs, o null para "todos" (ver
        # app/routes/base.py:modulos_permitidos_de). Se valida contra
        # MODULOS_APP para no guardar slugs inventados.
        modulos_json, tocar_modulos = None, False
        if 'modulos_permitidos' in data:
            if not sesion_admin_valida():
                return jsonify(success=False, error='Sesión de administración requerida para cambiar permisos'), 401
            tocar_modulos = True
            crudo_mod = data.get('modulos_permitidos')
            if crudo_mod is None:
                modulos_json = None  # "todos los modulos"
            elif isinstance(crudo_mod, list):
                invalidos = [m for m in crudo_mod if m not in MODULOS_APP]
                if invalidos:
                    return jsonify({'success': False,
                                    'error': f'Módulo(s) desconocido(s): {", ".join(invalidos)}'}), 400
                modulos_json = json.dumps(sorted(set(crudo_mod)))
            else:
                return jsonify({'success': False,
                                'error': 'modulos_permitidos debe ser una lista o null'}), 400

        # Número de empleado: texto, o null/'' para quitarlo.
        numero, tocar_numero = None, 'numero_empleado' in data
        if tocar_numero:
            numero, error = _normalizar_numero_empleado(data.get('numero_empleado'))
            if error:
                return jsonify({'success': False, 'error': error}), 400

        # Si solo se toca la tarjeta, los modulos o el numero, el nombre no es obligatorio.
        nombre = None
        if 'nombre' in data or not (tocar_tag or tocar_modulos or tocar_numero):
            nombre = str(data.get('nombre') or '').strip()
            error_nombre = _error_nombre_operario(nombre)
            if error_nombre:
                return jsonify({'success': False, 'error': error_nombre}), 400

        with db.engine.connect() as conn:
            if numero:
                dueno = _dueno_numero_empleado(conn, numero, op_id)
                if dueno:
                    return jsonify({'success': False,
                                    'error': f'Ese número de empleado ya es de "{dueno}"'}), 409
            if tocar_tag and not limpiar_tag:
                ocupado = _operario_por_tag(conn, tag_uid)
                if ocupado and ocupado[0] != op_id:
                    return jsonify({'success': False,
                                    'error': f'Esa tarjeta ya está asignada a '
                                             f'"{ocupado[1]}"'}), 409
                maquina = _maquina_por_tag(conn, tag_uid)
                if maquina:
                    return jsonify({'success': False,
                                    'error': f'Esa etiqueta es de la máquina '
                                             f'"{maquina["nombre"]}"'}), 409
            if nombre is not None:
                conn.execute(text("UPDATE operarios SET nombre=:nombre WHERE id=:id"),
                             {'nombre': nombre, 'id': op_id})
            if tocar_tag:
                conn.execute(text("UPDATE operarios SET tag_uid=:t WHERE id=:id"),
                             {'t': None if limpiar_tag else tag_uid, 'id': op_id})
            if tocar_modulos:
                conn.execute(text("UPDATE operarios SET modulos_permitidos=:m WHERE id=:id"),
                             {'m': modulos_json, 'id': op_id})
            if tocar_numero:
                conn.execute(text("UPDATE operarios SET numero_empleado=:n WHERE id=:id"),
                             {'n': numero, 'id': op_id})
            conn.commit()
        return jsonify({'success': True})
    except IntegrityError as e:
        if 'numero_empleado' in str(e):
            return jsonify({'success': False,
                            'error': 'Ese número de empleado ya es de otro operario'}), 409
        return jsonify({'success': False,
                        'error': 'Esa tarjeta ya está asignada a otro operario'}), 409
    except Exception as e:
        return error_interno(e)


@bp.route('/api/operarios/<op_id>', methods=['DELETE'])
@requiere_pin_admin
def api_operarios_delete(op_id):
    """Desactivar operario"""
    try:
        with db.engine.connect() as conn:
            conn.execute(text(
                "UPDATE operarios SET activo=0 WHERE id=:id"
            ), {'id': op_id})
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/operarios/<op_id>/activar', methods=['POST'])
@requiere_pin_admin
def api_operarios_activar(op_id):
    """Reactivar operario desactivado"""
    try:
        with db.engine.connect() as conn:
            conn.execute(text(
                "UPDATE operarios SET activo=1 WHERE id=:id"
            ), {'id': op_id})
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e)


# ==================== LOGIN EXCLUSIVO DE OPERARIOS ====================
#
# Al entrar al módulo de engastado el operario se identifica en el modal
# inicial. Ese login queda registrado en operario_logins y es exclusivo:
# mientras esté activo, ningún otro puesto puede entrar con el mismo
# operario. El navegador manda un latido periódico; si deja de llegar
# (cierre brusco del navegador, corte de luz), el login caduca solo.

LOGIN_CADUCIDAD_MINUTOS = 3  # sin latido durante este tiempo => login fantasma

# El barrido de logins caducados se llamaba en CADA GET /api/operarios/logins,
# que el navegador de cada PC sondea cada 750 ms: un UPDATE (un escritor
# SQLite) por poll, casi siempre sin nada que caducar. Con este freno se
# ejecuta como mucho una vez cada _EXPIRACION_CADA_S; los sitios donde el
# resultado tiene que ser inmediato (login manual, entrada por tarjeta) pasan
# forzar=True.
_EXPIRACION_CADA_S = 30
_ultima_expiracion = [0.0]
_expiracion_lock = threading.Lock()


def _expirar_logins_fantasma(conn, forzar=False):
    """Desactiva logins cuyo último latido es demasiado antiguo (con freno)."""
    if not forzar:
        ahora = time.monotonic()
        with _expiracion_lock:
            if ahora - _ultima_expiracion[0] < _EXPIRACION_CADA_S:
                return
            _ultima_expiracion[0] = ahora
    limite = (datetime.now() - timedelta(minutes=LOGIN_CADUCIDAD_MINUTOS)).isoformat()
    conn.execute(text(
        "UPDATE operario_logins SET activo=0 WHERE activo=1 AND ultimo_latido < :limite"
    ), {'limite': limite})


@bp.route('/api/operarios/login', methods=['POST'])
def api_operario_login():
    """Logear un operario en el módulo de engastado (login exclusivo).

    Devuelve 409 si el operario ya está dentro desde otro puesto.
    """
    try:
        import uuid
        data = request.get_json(silent=True) or {}
        nombre = (data.get('nombre') or '').strip()
        if not nombre:
            return jsonify({'success': False, 'error': 'Nombre es obligatorio'}), 400

        with db.engine.connect() as conn:
            # Solo entra quien está dado de alta y activo. Las pantallas ya
            # ofrecen únicamente esos nombres en su desplegable; sin esta
            # comprobación, una petición hecha a mano entraba con cualquier
            # texto, y ese texto es el que firma los carros en el report.
            dado_de_alta = conn.execute(text(
                "SELECT 1 FROM operarios WHERE nombre=:n AND activo=1"
            ), {'n': nombre}).fetchone()
            if not dado_de_alta:
                return jsonify({
                    'success': False,
                    'error': 'Ese operario no está dado de alta o está de baja. '
                             'Avisa al administrador (Admin → Operarios).'
                }), 403

            _expirar_logins_fantasma(conn, forzar=True)

            existente = conn.execute(text(
                "SELECT timestamp_login FROM operario_logins "
                "WHERE activo=1 AND operario_nombre=:n"
            ), {'n': nombre}).fetchone()
            if existente:
                conn.commit()  # persistir la expiración de fantasmas
                hora = (existente[0] or '')[11:16]
                msg = f'{nombre} ya está dentro del módulo en otro puesto'
                if hora:
                    msg += f' (desde las {hora})'
                return jsonify({'success': False, 'error': msg}), 409

            login_id = str(uuid.uuid4())
            ahora = datetime.now().isoformat()
            try:
                conn.execute(text(
                    "INSERT INTO operario_logins "
                    "(id, operario_nombre, timestamp_login, ultimo_latido, activo) "
                    "VALUES (:id, :n, :t, :t, 1)"
                ), {'id': login_id, 'n': nombre, 't': ahora})
                conn.commit()
            except IntegrityError:
                # Carrera: otro puesto se logeó con este nombre en el mismo instante
                return jsonify({
                    'success': False,
                    'error': f'{nombre} ya está dentro del módulo en otro puesto'
                }), 409

        return jsonify({'success': True, 'login_id': login_id})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/operarios/logout', methods=['POST'])
def api_operario_logout():
    """Cerrar el login del operario.

    Llamado también vía sendBeacon al cerrar/refrescar la pestaña, por lo
    que se acepta el JSON aunque llegue sin Content-Type application/json.
    """
    try:
        data = request.get_json(force=True, silent=True) or {}
        login_id = (data.get('login_id') or '').strip()
        if not login_id:
            return jsonify({'success': False, 'error': 'login_id es obligatorio'}), 400
        with db.engine.connect() as conn:
            conn.execute(text(
                "UPDATE operario_logins SET activo=0 WHERE id=:id"
            ), {'id': login_id})
            from app.routes.mangueras_trabajo import cerrar_tramos_login
            cerrar_tramos_login(conn, login_id)
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/operarios/login/latido', methods=['POST'])
def api_operario_latido():
    """Mantener vivo el login del operario (latido periódico del navegador).

    Si el login ya no está activo (caducó o un admin lo liberó) responde
    expirado=True; el frontend intentará re-logearse con el mismo nombre.
    """
    try:
        data = request.get_json(silent=True) or {}
        login_id = (data.get('login_id') or '').strip()
        if not login_id:
            return jsonify({'success': False, 'error': 'login_id es obligatorio'}), 400
        with db.engine.connect() as conn:
            res = conn.execute(text(
                "UPDATE operario_logins SET ultimo_latido=:t WHERE id=:id AND activo=1"
            ), {'t': datetime.now().isoformat(), 'id': login_id})
            conn.commit()
        if res.rowcount == 0:
            return jsonify({'success': False, 'expirado': True})
        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/operarios/logins', methods=['GET'])
def api_operario_logins_get():
    """Listar logins activos (quién está dentro del módulo ahora mismo).

    Incluye puesto_id/puesto_nombre cuando el login vino de un lector RFID
    asignado a un puesto: el frontend lo sondea para saltarse la selección
    manual de puesto (ver static/js/v3/v3-rfid-entrada.js).

    Con ?puesto_id=X, filtra a solo los logins de ESE puesto -- imprescindible
    para el gate global de login (ver static/js/shared/rfid-login.js): sin
    este filtro, cualquier PC que sondee "el ultimo login que aparezca en
    cualquier sitio" podria adoptar por error el login de OTRO puesto. El
    sondeo sin filtro (usado hoy por Engastado V3) sigue funcionando igual.
    """
    try:
        # Este sondeo lo hace el navegador de cada PC de puesto, asi que es el
        # sitio natural para detectar en que IP esta cada PC y poder anotarla
        # en Admin -> Red y placas (la funcion lleva su propio freno de
        # escritura: el sondeo es cada 750 ms).
        from app.routes.sistema import _pc_registrar
        _pc_registrar(request.remote_addr)

        puesto_id = (request.args.get('puesto_id') or '').strip() or None
        # Los PCs de mangueras/manguitos no tienen puesto: filtran por modulo,
        # que es lo que graba el lector RFID asignado a ese modulo. Los logins
        # con puesto no son suyos aunque digan manguitos: son de un puesto
        # versatil pasado a manguitos, y ese los sondea por su puesto_id.
        modulo = (request.args.get('modulo') or '').strip() or None
        # Si el lector esta casado con un PC (ver _pc_del_lector), su login
        # solo le sale al PC de esa IP: otro PC del mismo modulo no lo ve.
        # La IP la pone el servidor, no el navegador: no se puede suplantar.
        from app.routes.puestos import _ip_cliente
        with db.engine.connect() as conn:
            _expirar_logins_fantasma(conn)
            conn.commit()
            rows = conn.execute(text(
                "SELECT ol.id, ol.operario_nombre, ol.timestamp_login, ol.ultimo_latido, "
                "       ol.puesto_id, p.nombre, ol.modulo, ol.pc_ip "
                "FROM operario_logins ol LEFT JOIN puestos p ON p.id = ol.puesto_id "
                "WHERE ol.activo=1 "
                "  AND (:puesto_id IS NULL OR ol.puesto_id = :puesto_id) "
                "  AND (:modulo IS NULL OR (ol.modulo = :modulo AND ol.puesto_id IS NULL)) "
                "  AND (:modulo IS NULL OR ol.pc_ip IS NULL OR ol.pc_ip = :ip) "
                "ORDER BY ol.timestamp_login"
            ), {'puesto_id': puesto_id, 'modulo': modulo, 'ip': _ip_cliente()}).fetchall()
        return jsonify({'success': True, 'logins': [
            {'id': r[0], 'operario': r[1], 'desde': r[2], 'ultimo_latido': r[3],
             'puesto_id': r[4], 'puesto_nombre': r[5], 'modulo': r[6], 'pc_ip': r[7]}
            for r in rows
        ]})
    except Exception as e:
        return error_interno(e)


# ==================== SESION GLOBAL DE OPERARIO (gate de login) ====================
#
# operario_logins (arriba) es la sesion "de trabajo" -- exclusiva por
# operario, con latido, pensada para Engastado V3. Esto es distinto: una vez
# que un PC ve (via el sondeo con ?puesto_id=) que su operario ha pasado la
# tarjeta, adopta ese login guardando su identidad en la sesion de Flask de
# ESE navegador (vida corta, por pestaña/navegador), para que requiere_operario
# (app/auth.py) sepa quien esta detras de cada peticion sin volver a sondear.


@bp.route('/api/sesion/operario/adoptar', methods=['POST'])
def api_sesion_operario_adoptar():
    """Fija la sesion de Flask de este navegador a partir de un login_id ya
    creado (por un lector RFID). Llamado por static/js/shared/rfid-login.js
    tras detectar un login nuevo en el sondeo de /api/operarios/logins."""
    try:
        data = request.get_json(silent=True) or {}
        login_id = (data.get('login_id') or '').strip()
        if not login_id:
            return jsonify({'success': False, 'error': 'login_id es obligatorio'}), 400
        with db.engine.connect() as conn:
            row = conn.execute(text(
                "SELECT operario_nombre, pc_ip FROM operario_logins WHERE id=:id AND activo=1"
            ), {'id': login_id}).fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Ese login ya no está activo'}), 404
        nombre, pc_ip = row
        # La tarjeta se paso en el lector de otro PC: ese login es suyo.
        from app.routes.puestos import _ip_cliente
        if pc_ip and pc_ip != _ip_cliente():
            return jsonify({'success': False,
                            'error': 'Esa tarjeta se ha pasado en el lector de otro PC'}), 403
        session['operario_actual'] = nombre
        session['operario_login_id'] = login_id

        # Permisos: dedicar un PC a un modulo NO da acceso a ese modulo. Se
        # comprueba aqui para que la pantalla de login pueda avisar en el
        # acto ("falta de permisos, avisa al admin") en vez de mandar al
        # operario a una pagina 403 (ver app/auth.py:requiere_modulo).
        from app.routes.puestos import _pc_identidad, ROL_MANGUITOS_MANGUERAS, MODULOS_COMPARTIDOS
        from app.routes.base import operario_puede
        from app.auth import gate_operario_activo
        modulo, _, _ = _pc_identidad()
        permitido = True
        if gate_operario_activo() and modulo:
            modulos = MODULOS_COMPARTIDOS if modulo == ROL_MANGUITOS_MANGUERAS else (modulo,)
            permitido = any(operario_puede(nombre, destino) for destino in modulos)

        return jsonify({'success': True, 'operario_nombre': nombre,
                        'modulo': modulo, 'permitido': permitido})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/sesion/operario', methods=['GET'])
def api_sesion_operario_get():
    """Operario adoptado en la sesion de ESTE navegador, o null si no hay
    ninguno (o si su login de servidor ya caduco por falta de latido).

    Incluye login_id: lo usa Engastado V3 (ver static/js/v3/v3-estado.js)
    para reutilizar la identificacion ya hecha en el gate global y no volver
    a pedir tarjeta al entrar al modulo -- ese login_id es el mismo id de
    operario_logins que ya gestiona el latido del gate, asi que V3 puede
    seguir usandolo tal cual para su propio latido."""
    try:
        nombre = session.get('operario_actual')
        login_id = session.get('operario_login_id')
        if not nombre or not login_id:
            return jsonify({'success': True, 'operario_nombre': None, 'login_id': None})
        with db.engine.connect() as conn:
            _expirar_logins_fantasma(conn)
            conn.commit()
            vivo = conn.execute(text(
                "SELECT 1 FROM operario_logins WHERE id=:id AND activo=1"
            ), {'id': login_id}).fetchone()
        if not vivo:
            session.pop('operario_actual', None)
            session.pop('operario_login_id', None)
            return jsonify({'success': True, 'operario_nombre': None, 'login_id': None})
        return jsonify({'success': True, 'operario_nombre': nombre, 'login_id': login_id})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/sesion/operario/salir', methods=['POST'])
def api_sesion_operario_salir():
    """Cierra la sesion de operario de ESTE navegador Y desactiva su login en
    el servidor: es una salida real, no solo un olvido local. Si no
    desactivaramos el login, volver a /login antes de que caduque solo (3
    min sin latido) lo adoptaria de nuevo sin pasar la tarjeta -- justo el
    bug que esto corrige.

    Con 'solo_esta_ventana' (engastado con dos ventanas en el mismo PC, ver
    static/js/v3/v3-ventanas.js) se cierra solo el login que manda la ventana
    ('login_id', vacío si no tenía), y la sesión del navegador solo si es ese
    mismo login. Si la sesión es del operario de la otra ventana, se queda: si
    no, la segunda ventana al salir echaba al primero.
    """
    datos = request.get_json(silent=True) or {}
    if datos.get('solo_esta_ventana'):
        login_ventana = (datos.get('login_id') or '').strip()
        if login_ventana:
            with db.engine.connect() as conn:
                conn.execute(text("UPDATE operario_logins SET activo=0 WHERE id=:id"),
                             {'id': login_ventana})
                from app.routes.mangueras_trabajo import cerrar_tramos_login
                cerrar_tramos_login(conn, login_ventana)
                conn.commit()
            if login_ventana == session.get('operario_login_id'):
                session.pop('operario_actual', None)
                session.pop('operario_login_id', None)
        return jsonify({'success': True})

    login_id = session.get('operario_login_id')
    if login_id:
        with db.engine.connect() as conn:
            conn.execute(text("UPDATE operario_logins SET activo=0 WHERE id=:id"), {'id': login_id})
            from app.routes.mangueras_trabajo import cerrar_tramos_login
            cerrar_tramos_login(conn, login_id)
            conn.commit()
    session.pop('operario_actual', None)
    session.pop('operario_login_id', None)
    return jsonify({'success': True})


@bp.route('/api/sesion/operario/latido', methods=['POST'])
def api_sesion_operario_latido():
    """Late de la sesion de operario de ESTE navegador mientras navega por
    /modules y el resto de la app. Sin esto, operario_logins caducaria solo
    a los 3 minutos (ver _expirar_logins_fantasma) aunque el operario siga
    trabajando -- el login por tarjeta global no tenia ningun latido propio
    (a diferencia del de Engastado V3, que si lo tiene)."""
    login_id = session.get('operario_login_id')
    if not login_id:
        return jsonify({'success': False})
    with db.engine.connect() as conn:
        res = conn.execute(text(
            "UPDATE operario_logins SET ultimo_latido=:t WHERE id=:id AND activo=1"
        ), {'t': datetime.now().isoformat(), 'id': login_id})
        conn.commit()
    if res.rowcount == 0:
        session.pop('operario_actual', None)
        session.pop('operario_login_id', None)
        return jsonify({'success': False, 'expirado': True})
    return jsonify({'success': True})


@bp.route('/api/operarios/logins/<login_id>/liberar', methods=['POST'])
@requiere_pin_admin
def api_operario_login_liberar(login_id):
    """Liberar a la fuerza un login (admin): expulsa al operario del módulo."""
    try:
        with db.engine.connect() as conn:
            conn.execute(text(
                "UPDATE operario_logins SET activo=0 WHERE id=:id"
            ), {'id': login_id})
            from app.routes.mangueras_trabajo import cerrar_tramos_login
            cerrar_tramos_login(conn, login_id)
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e)


# ==================== RFID ENTRY FOR ENGASTADO V3 ====================
#
# Dedicated RFID reader at Engastado V3 workstation entrance. Operario scans
# card to automatically log in to the module. Called by ESP32 firmware.
#
# Cada lector puede estar asignado a un puesto concreto desde Admin ->
# Lectores RFID (ver app/routes/sistema.py, endpoints /api/esp32/rfid/devices
# y el registro que se guarda en data/esp32_rfid_devices.json). Si lo está,
# el PC no tiene que preguntar el puesto: esta ruta se lo devuelve ya
# resuelto junto con el operario.


def _rfid_devices_file_path():
    base = current_app.config.get('DATA_DIR') or os.path.join(os.path.dirname(current_app.root_path), 'data')
    return os.path.join(base, 'esp32_rfid_devices.json')


def _destino_del_lector(device_id):
    """(puesto_id, puesto_nombre, modulo) asignados a ese lector.

    Un lector se asigna, desde Admin -> Lectores RFID, o bien a un PUESTO de
    engastado, o bien a un MODULO completo (mangueras/manguitos, que no
    tienen puestos). Cualquiera de los dos sirve para que el PC sepa que
    logins son suyos al sondear /api/operarios/logins.
    """
    if not device_id:
        return None, None, None
    try:
        with open(_rfid_devices_file_path(), encoding='utf-8') as f:
            devs = json.load(f)
    except Exception:
        return None, None, None
    dev = devs.get(device_id) or {}
    modulo = dev.get('modulo') or None
    if modulo:
        return None, dev.get('puesto_nombre') or None, modulo
    puesto_id = dev.get('puesto_id') or None
    if puesto_id:
        # Un puesto versatil pasado a manguitos (boton de la pantalla de
        # login) lleva a su lector con el: el login sigue siendo DE ESE
        # puesto, pero se comprueban los permisos de manguitos/mangueras.
        from app.routes.puestos import modo_del_puesto
        from repositories.puesto_repository import PuestoRepository
        try:
            puesto = PuestoRepository(db).obtener_puesto(puesto_id)
        except Exception:
            puesto = None
        return puesto_id, dev.get('puesto_nombre') or None, modo_del_puesto(puesto)
    return None, None, None


def _pc_del_lector(device_id):
    """IP del PC concreto al que va un lector de mangueras/manguitos, o None.

    Dos PCs pueden estar dedicados al mismo modulo (dos puestos de mangueras
    y manguitos), y sondeando solo por modulo los dos adoptaban el login de
    cualquiera de los dos lectores: se abrian las dos pantallas con el mismo
    operario. Con el lector casado a la IP de su PC (Admin -> Lectores RFID),
    el login solo se le enseña a ese PC. Sin IP, como antes: todo el modulo.
    """
    if not device_id:
        return None
    try:
        with open(_rfid_devices_file_path(), encoding='utf-8') as f:
            devs = json.load(f)
    except Exception:
        return None
    dev = devs.get(device_id) or {}
    if not dev.get('modulo'):
        return None
    return (dev.get('pc_ip') or '').strip() or None


def _rfid_estado_file_path():
    base = current_app.config.get('DATA_DIR') or os.path.join(os.path.dirname(current_app.root_path), 'data')
    return os.path.join(base, 'rfid_entrada_estado.json')


def _rfid_estado_registrar(estado, motivo='', error_code='', device_id=None, tag_uid=None,
                           puesto_id=None, puesto_nombre=None, operario_nombre=None,
                           modulo=None, consejo='', pc_ip=None):
    """Guarda el ultimo estado de entrada RFID para mostrar feedback en UI.

    Se conserva un historial corto (ultimos 120) para tolerar que haya varias
    pantallas sondeando a la vez y no perder un rechazo entre sondeos.

    modulo se guarda porque los PCs de mangueras/manguitos no tienen puesto y
    filtran por ahi. consejo es la accion concreta que puede hacer quien lee
    el mensaje ("avisa al administrador", "pasa la tarjeta otra vez"...): sin
    eso un rechazo deja al operario parado sin saber que hacer.
    """
    entrada = {
        'ts': datetime.now().isoformat(),
        'estado': estado,
        'motivo': motivo or '',
        'consejo': consejo or '',
        'error_code': error_code or '',
        'device_id': (device_id or '')[:32],
        'tag_uid': (tag_uid or '')[:20],
        'puesto_id': (puesto_id or '')[:24],
        'puesto_nombre': puesto_nombre or '',
        'modulo': (modulo or '')[:24],
        # Solo en lectores casados con un PC concreto (ver _pc_del_lector)
        'pc_ip': (pc_ip or '')[:45],
        'operario_nombre': operario_nombre or '',
    }

    # read-modify-write at\u00f3mico (candado + os.replace en app/estado_json.py):
    # varias pantallas sondean este fichero cada 750 ms y antes pod\u00edan leerlo a
    # medio escribir. El JSON va con ensure_ascii=False (lo hace estado_json):
    # los motivos llevan acentos y flechas ('Admin \u2192 Operarios').
    def _append(eventos):
        if not isinstance(eventos, list):
            eventos = []
        eventos.append(entrada)
        return eventos[-120:]
    _json_actualizar(_rfid_estado_file_path(), [], _append)


@bp.route('/api/rfid/entrada/estado', methods=['GET'])
def api_rfid_entrada_estado():
    """Devuelve el último evento de entrada RFID que le incumbe a este PC.

    Query params:
      - puesto_id: este PC es ese puesto de engastado
      - modulo:    este PC esta dedicado a ese modulo (mangueras/manguitos)
      - since:     devuelve solo eventos con ts > since (ISO datetime)

    Un evento le incumbe a un PC si viene de SU puesto, de SU modulo, o de un
    lector SIN ASIGNAR. Ese ultimo caso es a proposito: un lector que nadie ha
    casado con un puesto ni con un modulo no "pertenece" a ningun PC, asi que
    si no se enseñara en todos, el operario se quedaria mirando la pantalla
    sin que pasara nada y sin saber por que.
    """
    try:
        puesto_id = (request.args.get('puesto_id') or '').strip()[:24]
        modulo = (request.args.get('modulo') or '').strip()[:24]
        since = (request.args.get('since') or '').strip()

        try:
            with open(_rfid_estado_file_path(), encoding='utf-8') as f:
                eventos = json.load(f)
        except Exception:
            eventos = []

        from app.routes.puestos import _ip_cliente
        ip = _ip_cliente()

        def _me_incumbe(ev):
            ev_puesto = (ev.get('puesto_id') or '').strip()
            ev_modulo = (ev.get('modulo') or '').strip()
            if not ev_puesto and not ev_modulo:
                return True                      # lector sin asignar
            if puesto_id and ev_puesto == puesto_id:
                return True
            if modulo and ev_modulo == modulo and not ev_puesto:
                # (con puesto: es de un puesto versatil pasado a manguitos)
                # Lector casado con un PC: el aviso es solo para ese PC
                ev_pc = (ev.get('pc_ip') or '').strip()
                return not ev_pc or ev_pc == ip
            # Un PC que no dice quien es (Engastado V3 clasico) lo ve todo
            return not puesto_id and not modulo

        # Se devuelven TODOS los nuevos, no solo el ultimo: un mismo escaneo
        # puede dejar un aviso ('este lector no esta asignado') seguido de un
        # 'ok', y quedarnos con el ultimo se comeria el aviso. 'evento' se
        # mantiene (= el mas reciente) por compatibilidad con Engastado V3.
        nuevos = []
        for ev in eventos:
            if not _me_incumbe(ev):
                continue
            ts = ev.get('ts') or ''
            if since and ts and ts <= since:
                continue
            nuevos.append(ev)

        nuevos = nuevos[-20:]
        return jsonify({'success': True,
                        'evento': nuevos[-1] if nuevos else None,
                        'eventos': nuevos})
    except Exception as e:
        return error_interno(e)


@bp.route('/api/puestos/engastado_v3/entrada', methods=['POST'])
def api_engastado_v3_entrada():
    """RFID card scan at Engastado V3 workstation entrance.

    ESP32 reader sends the card's UID (hex string) and its own device_id.
    This endpoint:
    1. Looks up operario by tag_uid in database
    2. Creates/reuses operario_logins session (exclusive login)
    3. If the reading device has a puesto assigned (Admin -> Lectores RFID),
       resolves it so the frontend can skip the manual puesto-selection step
    4. Returns operario name + login_id (+ puesto, if any) for the frontend

    Request:  { "tag_uid": "A1B2C3D4", "device_id": "a1b2c3d4e5f6" }
    Response 200:
      {
        "success": true,
        "operario_nombre": "Juan Pérez",
        "login_id": "uuid-here",
        "puesto_id": "puesto_001",       (null si el lector no tiene puesto asignado)
        "puesto_nombre": "Engastado 1",  (null si no aplica)
        "message": "Entrada registrada"
      }
    Response 404:
      {
        "success": false,
        "error": "Tarjeta RFID no registrada"
      }
    Response 409:
      {
        "success": false,
        "error": "Juan Pérez ya está dentro del módulo en otro puesto"
      }
    """
    # Fuera del try: si algo peta mas abajo, el except de esta funcion sigue
    # sabiendo de que lector y de que tarjeta venia el escaneo, para que el
    # aviso llegue SOLO a la pantalla que le corresponde.
    tag_uid, device_id = '', None
    puesto_id, puesto_nombre, modulo_lector, pc_ip = None, None, None, None
    try:
        data = request.get_json(silent=True) or {}
        tag_uid = (data.get('tag_uid') or '').strip().upper()
        device_id = (data.get('device_id') or '').strip()[:32] or None
        if not tag_uid:
            _rfid_estado_registrar('rechazo', 'tag_uid es obligatorio', 'BAD_REQUEST',
                                   device_id=device_id, tag_uid=tag_uid)
            return jsonify({'success': False, 'error': 'tag_uid es obligatorio'}), 400

        # Mantener el ultimo-tag para compatibilidad con flujos legacy de Admin.
        # La asignacion nueva usa una captura armada por device_id y no consume
        # esta bandeja global.
        try:
            from app.routes.sistema import _esp32_tags_file
            _json_guardar(_esp32_tags_file(), {'uid': tag_uid, 'device_id': device_id,
                                               'carro': '', 'ts': datetime.now().isoformat()})
        except Exception:
            current_app.logger.exception('No se pudo registrar la ultima tarjeta vista (lector RFID)')

        # Deja constancia en el historial de eventos (Admin -> Diagnóstico
        # ESP32): es la única forma de comprobar en remoto que un lector de
        # puesto realmente lee tarjetas, sin depender solo de su 'online'.
        def _log(detalle, operario=''):
            try:
                from app.routes.sistema import _esp32_registrar_evento
                _esp32_registrar_evento({
                    'tipo': 'entrada_rfid', 'fase': '', 'device_id': device_id or '',
                    'carro': '', 'puesto': puesto_id or '', 'operario': operario,
                    'lote': '', 'grupo': '', 'uid': tag_uid, 'detalle': detalle,
                    'ts': datetime.now().isoformat(),
                })
            except Exception:
                current_app.logger.exception('No se pudo registrar el evento de entrada RFID')

        puesto_id, puesto_nombre, modulo_lector = _destino_del_lector(device_id)
        pc_ip = _pc_del_lector(device_id)

        # Todos los rechazos de aqui abajo comparten estos datos: se fijan una
        # vez para que ninguno se quede sin decir de que lector viene ni a que
        # PC le incumbe (es lo que hace que el mensaje llegue a la pantalla).
        def _rechazo(motivo, code, consejo='', operario=''):
            _log(motivo, operario)
            _rfid_estado_registrar('rechazo', motivo, code, consejo=consejo,
                                   device_id=device_id, tag_uid=tag_uid,
                                   puesto_id=puesto_id, puesto_nombre=puesto_nombre,
                                   modulo=modulo_lector, operario_nombre=operario,
                                   pc_ip=pc_ip)

        # Lector que nadie ha casado con un puesto ni con un modulo: el login
        # se crea igual (Engastado V3 clasico sondea sin filtrar y sigue
        # funcionando), pero ningun PC con identidad lo va a reconocer como
        # suyo. Sin este aviso, el operario pasa la tarjeta y no pasa NADA.
        if not puesto_id and not modulo_lector:
            _rfid_estado_registrar(
                'aviso',
                'Este lector no está asignado a ningún puesto ni módulo',
                'LECTOR_SIN_ASIGNAR',
                consejo='Avisa al administrador: Admin → Lectores RFID, '
                        'asigna este lector a su puesto o a su módulo.',
                device_id=device_id, tag_uid=tag_uid)

        with db.engine.connect() as conn:
            # Look up operario by RFID tag
            op = _operario_por_tag(conn, tag_uid)
            if not op:
                # Etiqueta de una máquina (maquinas_rfid.py): no es un login. El
                # navegador del puesto la recoge por sondeo. 'operario_nombre' es
                # lo que la placa enseña en pantalla.
                maquina = _maquina_por_tag(conn, tag_uid)
                if maquina:
                    texto = maquina['matricula'] or maquina['nombre']
                    if not puesto_id:
                        motivo = f'Máquina {texto}: este lector no está en un puesto de engastado'
                        _rechazo(motivo, 'MAQUINA_SIN_PUESTO',
                                 consejo='Pásala por el lector de tu puesto. Si es este, avisa al '
                                         'administrador (Admin → Lectores RFID).')
                        return jsonify({'success': False, 'error': motivo}), 409
                    from app.routes.maquinas_rfid import registrar_lectura
                    registrar_lectura(puesto_id, maquina['id'])
                    _log(f'Máquina leída: {texto}')
                    return jsonify({
                        'success': True,
                        'tipo': 'maquina',
                        'operario_nombre': f'MAQ {texto}',
                        'login_id': None,
                        'puesto_id': puesto_id,
                        'puesto_nombre': puesto_nombre,
                        'message': 'Máquina leída'
                    }), 200

                _rechazo('Tarjeta RFID no registrada', 'TAG_NO_REG',
                         consejo='Avisa al administrador para que dé de alta tu tarjeta '
                                 '(Admin → Operarios → Capturar tag).')
                return jsonify({
                    'success': False,
                    'error': 'Tarjeta RFID no registrada'
                }), 404

            op_id, nombre = op

            # Permisos: si el lector sabe a que modulo pertenece, se comprueba
            # AQUI, antes de crear el login. Si no, se crearia un login que el
            # PC adoptaria para rebotarlo acto seguido, gastando de paso el
            # login exclusivo del operario para nada.
            if modulo_lector and gate_operario_activo():
                from app.routes.base import operario_puede, MODULOS_APP
                from app.routes.puestos import ROL_MANGUITOS_MANGUERAS, MODULOS_COMPARTIDOS, MODULOS_APP_LABEL
                modulos = MODULOS_COMPARTIDOS if modulo_lector == ROL_MANGUITOS_MANGUERAS else (modulo_lector,)
                if not any(operario_puede(nombre, destino) for destino in modulos):
                    etiqueta = MODULOS_APP_LABEL.get(modulo_lector) or MODULOS_APP.get(modulo_lector, {}).get('label', modulo_lector)
                    motivo = (f'Acceso denegado a {etiqueta}: '
                              f'{nombre} no tiene permiso para este módulo')
                    _rechazo(motivo, 'SIN_PERMISO', operario=nombre,
                             consejo='Contacta con el administrador para que te dé acceso '
                                     '(Admin → Operarios → Módulos permitidos).')
                    return jsonify({'success': False, 'error': motivo}), 403

            # Check if operario already has active session
            _expirar_logins_fantasma(conn, forzar=True)
            existente = conn.execute(text(
                "SELECT ol.id, ol.puesto_id, ol.modulo, p.nombre, ol.pc_ip "
                "FROM operario_logins ol LEFT JOIN puestos p ON p.id = ol.puesto_id "
                "WHERE ol.activo=1 AND ol.operario_nombre=:n"
            ), {'n': nombre}).fetchone()

            if existente:
                (login_id, existente_puesto_id, existente_modulo,
                 existente_puesto_nombre, existente_pc_ip) = existente
                mismo_lector = (existente_puesto_id == puesto_id
                                and existente_modulo == modulo_lector
                                and (existente_pc_ip or None) == pc_ip)
                if not mismo_lector:
                    # Tarjeta ya activa en OTRO puesto/módulo/PC: no se mueve
                    # sola (un login "viajando" solo con pasar la tarjeta en
                    # cualquier lector -incluido el del carro- dejaría dos
                    # puestos creyendo tener al mismo operario a la vez).
                    if existente_puesto_nombre:
                        donde = existente_puesto_nombre
                    elif existente_pc_ip:
                        donde = f'otro PC ({existente_pc_ip})'
                    else:
                        donde = 'otro puesto'
                    motivo = f'{nombre} ya está activo en {donde}'
                    _rechazo(motivo, 'ALREADY_ACTIVE', operario=nombre,
                             consejo='Cierra la sesión en ese puesto antes de entrar aquí, '
                                     'o pide a un administrador que la libere (Admin → Operarios).')
                    return jsonify({'success': False, 'error': motivo}), 409

                # Mismo lector/puesto que ya tenía: re-lectura idempotente
                # (confirma presencia, no crea ni mueve nada).
                _log('Sesión existente reutilizada', nombre)
                _rfid_estado_registrar('ok', 'Sesión existente reutilizada', 'OK_REUSED',
                                       device_id=device_id, tag_uid=tag_uid,
                                       puesto_id=puesto_id, puesto_nombre=puesto_nombre,
                                       modulo=modulo_lector, operario_nombre=nombre,
                                       pc_ip=pc_ip)
                return jsonify({
                    'success': True,
                    'operario_nombre': nombre,
                    'login_id': login_id,
                    'puesto_id': puesto_id,
                    'puesto_nombre': puesto_nombre,
                    'message': 'Sesión existente reutilizada'
                }), 200

            # Create new session
            import uuid
            login_id = str(uuid.uuid4())
            ahora = datetime.now().isoformat()
            try:
                conn.execute(text(
                    "INSERT INTO operario_logins "
                    "(id, operario_nombre, timestamp_login, ultimo_latido, activo, puesto_id, modulo, pc_ip) "
                    "VALUES (:id, :n, :t, :t, 1, :p, :m, :ip)"
                ), {'id': login_id, 'n': nombre, 't': ahora, 'p': puesto_id, 'm': modulo_lector,
                    'ip': pc_ip})
                conn.commit()
            except IntegrityError:
                # Race condition: operario logged in from another workstation
                motivo = f'{nombre} ya está dentro del módulo en otro puesto'
                _rechazo(motivo, 'ALREADY_ACTIVE', operario=nombre,
                         consejo='Cierra la sesión en el otro puesto, o pide a un '
                                 'administrador que la libere (Admin → Operarios).')
                return jsonify({'success': False, 'error': motivo}), 409

            _log('Entrada registrada', nombre)
            _rfid_estado_registrar('ok', 'Entrada registrada', 'OK_NEW',
                                   device_id=device_id, tag_uid=tag_uid,
                                   puesto_id=puesto_id, puesto_nombre=puesto_nombre,
                                   modulo=modulo_lector, operario_nombre=nombre,
                                   pc_ip=pc_ip)
            return jsonify({
                'success': True,
                'operario_nombre': nombre,
                'login_id': login_id,
                'puesto_id': puesto_id,
                'puesto_nombre': puesto_nombre,
                'message': 'Entrada registrada'
            }), 200

    except Exception as e:
        # Al operario que esta delante del lector un "error interno del
        # servidor" no le dice nada ni le deja hacer nada: se le da el motivo
        # en su idioma y el paso siguiente. El detalle tecnico va al log con
        # su referencia (ver error_interno).
        try:
            _rfid_estado_registrar(
                'rechazo', 'No se pudo procesar la tarjeta (fallo del servidor)',
                'SERVER_ERR',
                consejo='Vuelve a pasar la tarjeta. Si sigue igual, avisa al administrador.',
                device_id=device_id, tag_uid=tag_uid,
                puesto_id=puesto_id, puesto_nombre=puesto_nombre,
                modulo=modulo_lector, pc_ip=pc_ip)
        except Exception:
            pass
        return error_interno(e, clave='error')
