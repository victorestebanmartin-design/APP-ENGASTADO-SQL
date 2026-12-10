"""
Progreso de bonos: registro por terminal, parciales y ponderado.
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
import traceback
import tempfile
import threading
from collections import Counter
from datetime import datetime
import pandas as pd

from repositories.proyecto_repository import ProyectoRepository
from repositories.orden_repository import OrdenRepository
from repositories.codigo_corte_repository import CodigoCorteRepository
from repositories.bono_repository import BonoRepository, CarroRepository
from repositories.puesto_repository import PuestoRepository
from repositories.maquina_repository import MaquinaRepository
from repositories.sesion_trabajo_repository import SesionTrabajoRepository
from app.excel_manager import ExcelManager, leer_excel_cacheado
from app.ficheros import reemplazar_con_reintento as _reemplazar_con_reintento
from app.auth import (
    requiere_pin_admin,
    proteccion_activa,
    sesion_admin_valida,
    marcar_sesion_admin,
    cerrar_sesion_admin,
)
from app.routes.base import (
    _ruta_progreso_bono,
    bp, db, error_interno, allowed_file, _ruta_upload_segura,
    _ahora_iso, _detectar_hoja, _es_error_nombre_bono_duplicado,
)

# Un lock por bono: dos terminales del mismo bono no se pisan, pero bonos
# distintos pueden escribir en paralelo sin bloquearse entre sí.
_progreso_locks_meta = threading.Lock()
_progreso_locks: dict = {}


def _obtener_lock_progreso(nombre_bono: str) -> threading.Lock:
    with _progreso_locks_meta:
        if nombre_bono not in _progreso_locks:
            _progreso_locks[nombre_bono] = threading.Lock()
        return _progreso_locks[nombre_bono]


def _escribir_progreso_atomico(path: str, progreso: dict) -> None:
    """Escribe el JSON de progreso de forma atómica (tempfile + os.replace).
    Evita dejar un archivo truncado si el proceso falla durante la escritura."""
    dir_ = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=dir_, suffix='.tmp', prefix='progreso_')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(progreso, f, indent=2, ensure_ascii=False)
        _reemplazar_con_reintento(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def leer_progreso(nombre_bono: str) -> dict:
    """Progreso guardado de un bono ({} si aún no hay), leído bajo su candado
    para no tener el fichero abierto justo cuando otro hilo lo sustituye."""
    path = _ruta_progreso_bono(nombre_bono)
    with _obtener_lock_progreso(nombre_bono):
        if not os.path.exists(path):
            return {}
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)


# ==================== API DE PROGRESO ====================

@bp.route('/api/bonos/<path:nombre_bono>/progreso', methods=['GET'])
def api_bonos_progreso_get(nombre_bono):
    """Obtener progreso guardado de un bono"""
    try:
        progreso = leer_progreso(nombre_bono)

        return jsonify({
            'success': True,
            'progreso': progreso
        })
        
    except Exception as e:
        return error_interno(e, 'Error al cargar progreso')


def _terminales_disponibles_bono(nombre_bono):
    """Devuelve el conjunto (set) de terminales que tienen datos en los archivos
    del bono. Lógica compartida por el endpoint de terminales-disponibles y por
    el cálculo de si un bono está finalizado. Devuelve None si el bono no existe."""
    bono_repo = BonoRepository(db)
    bono = bono_repo.obtener_bono_por_nombre(nombre_bono)

    if not bono:
        return None

    orden_repo = OrdenRepository(db)
    ordenes = orden_repo.obtener_ordenes_por_bono(bono['id'])

    terminales_con_datos = set()
    upload_folder = current_app.config['UPLOAD_FOLDER']

    # Para cada orden, obtener el archivo y extraer terminales
    archivos_procesados = set()
    for orden in ordenes:
        archivo = orden.get('archivo_excel')
        if not archivo or archivo in archivos_procesados:
            continue

        archivos_procesados.add(archivo)
        filepath = os.path.join(upload_folder, archivo)

        if not os.path.exists(filepath):
            continue

        try:
            # Cargar Excel
            df = leer_excel_cacheado(filepath)

            def _terminal_valido(val):
                t = str(val).strip().upper()
                return t and t != 'S/T' and t != 'NAN'

            # Extraer terminales SOLO si realmente se engastan en ese lado.
            # Si el elemento de ese lado termina en '*', el terminal NO se engasta
            # ahí, por lo que NO debe ofrecerse como terminal seleccionable.
            tiene_de   = 'De Terminal' in df.columns
            tiene_para = 'Para Terminal' in df.columns
            for _, fila in df.iterrows():
                # Ignorar filas auxiliares (sin Cod. cable o sin Sección) — mismo
                # criterio que el engaste (agrupar_por_cable_elemento) y el conteo
                # de crimps. Un terminal cuyas filas no tienen Cod. cable/Sección no
                # genera ningún paquete, así que NO debe ofrecerse como seleccionable.
                cod = str(fila.get('Cod. cable', '')).strip()
                if cod == '' or cod.lower() == 'nan':
                    continue
                sec_raw = fila.get('Sección', fila.get('Seccion', ''))
                sec = str(sec_raw).strip()
                if sec == '' or sec.lower() == 'nan':
                    continue

                if tiene_de:
                    de_term = fila.get('De Terminal', '')
                    de_no_poner = str(fila.get('De Elemento', '')).strip().endswith('*')
                    if _terminal_valido(de_term) and not de_no_poner:
                        terminales_con_datos.add(str(de_term).strip().upper())
                if tiene_para:
                    para_term = fila.get('Para Terminal', '')
                    para_no_poner = str(fila.get('Para Elemento', '')).strip().endswith('*')
                    if _terminal_valido(para_term) and not para_no_poner:
                        terminales_con_datos.add(str(para_term).strip().upper())

        except Exception as e:
            print(f"Error procesando archivo {archivo}: {e}")
            continue

    return terminales_con_datos


def _terminales_trabajables(terminales):
    """De los terminales de un bono, los que alguien puede llegar a engastar.

    Quedan fuera los pelados (KN-...), los ignorados (Admin -> Terminales) y los
    que no están en ninguna máquina activa: nadie los trabaja, así que no pueden
    contar para dar el bono por terminado.
    """
    filas = db.session.execute(text("""
        SELECT DISTINCT UPPER(mt.terminal_codigo)
        FROM maquinas_terminales mt
        JOIN maquinas m ON m.id = mt.maquina_id
        WHERE mt.activo = 1 AND m.activo = 1
    """)).fetchall()
    asignados = {r[0] for r in filas}
    ignorados = _terminales_ignorados()
    return {t for t in terminales
            if t.upper() in asignados
            and not _terminal_descartado(t, ignorados)}


def _terminales_ignorados():
    """Códigos (en mayúsculas) desactivados en Admin -> Terminales."""
    return {r[0].upper() for r in db.session.execute(
        text("SELECT terminal_codigo FROM terminales_ignorados")).fetchall()}


def _terminal_descartado(terminal, ignorados):
    """True si el terminal no se pone por decisión: pelados (KN-...) o desactivado."""
    t = terminal.upper()
    return t.startswith('KN-') or t in ignorados


def _numeros_empleado():
    """{nombre: número de empleado} de los operarios que lo tienen.

    Engastado identifica al operario por el nombre, así que un nombre repetido
    queda fuera: elegir uno de los dos sería inventarse quién fue. Un fallo aquí
    no puede impedir guardar el progreso ni sacar el report.
    """
    try:
        filas = db.session.execute(text("SELECT nombre, numero_empleado FROM operarios")).fetchall()
    except Exception:
        current_app.logger.exception('No se pudieron leer los números de empleado')
        return {}
    veces = Counter(f[0] for f in filas)
    return {f[0]: f[1] for f in filas if f[1] and veces[f[0]] == 1}


def _operario_para_registro(nombre):
    """Campos del operario para carros_registro. El número va copiado, como la
    máquina: el report sigue diciendo el de aquel día aunque luego cambie."""
    campos = {'operario': nombre}
    numero = _numeros_empleado().get(nombre)
    if numero:
        campos['operario_numero'] = numero
    return campos


def _bono_finalizado(nombre_bono, terminales=None):
    """Determina si un bono está finalizado: tiene al menos un terminal
    trabajable y TODOS ellos están marcados como 'completado' en el progreso
    guardado (ver _terminales_trabajables). Devuelve False si el bono no tiene
    terminales o no hay progreso."""
    try:
        if terminales is None:
            terminales = _terminales_disponibles_bono(nombre_bono)

        if terminales:
            terminales = _terminales_trabajables(terminales)

        if not terminales:
            return False

        progreso = leer_progreso(nombre_bono)
        if not progreso:
            return False

        for terminal in terminales:
            info = progreso.get(terminal)
            if not info or info.get('estado') != 'completado':
                return False

        return True
    except Exception:
        return False


def liberar_carros_de_bono(bono_id, conn=None):
    """Cierra un bono finalizado: carros a 'disponible', bono y órdenes a
    'completado'. Idempotente: sin carros ni órdenes pendientes no hace nada.

    Las órdenes conservan su carro_numero (los reports lo usan); lo que cambia
    es que el carro deja de apuntar al bono, y por eso vuelve a poder recibir
    otra orden. Devuelve los números de carro liberados.
    """
    def _hacer(c):
        carros = [r[0] for r in c.execute(
            text("SELECT numero FROM carros WHERE bono_id = :b ORDER BY numero"), {'b': bono_id})]
        c.execute(text("UPDATE carros SET bono_id = NULL, estado = 'disponible' WHERE bono_id = :b"),
                  {'b': bono_id})
        c.execute(text("UPDATE bonos SET estado = 'completado' WHERE id = :b"), {'b': bono_id})
        c.execute(text(
            "UPDATE ordenes_produccion SET estado = 'completado', fecha_completado = datetime('now') "
            "WHERE bono_id = :b AND estado NOT IN ('completado', 'cancelado')"), {'b': bono_id})
        return carros

    if conn is not None:
        return _hacer(conn)
    with db.engine.begin() as c:
        return _hacer(c)


def _liberar_si_finalizado(nombre_bono):
    """Si el bono acaba de quedar finalizado, libera sus carros. Devuelve la
    lista de carros liberados (vacía si no procede). Un fallo aquí no debe
    tumbar el guardado del progreso, que ya está escrito: se registra y sigue."""
    try:
        bono = BonoRepository(db).obtener_bono_por_nombre(nombre_bono)
        if not bono or bono['estado'] != 'activo' or not _bono_finalizado(nombre_bono):
            return []
        return liberar_carros_de_bono(bono['id'])
    except Exception as e:
        current_app.logger.error(f'No se pudieron liberar los carros del bono {nombre_bono}: {e}')
        return []


@bp.route('/api/bonos/<path:nombre_bono>/terminales-disponibles', methods=['GET'])
def api_bonos_terminales_disponibles(nombre_bono):
    """Obtener terminales que tienen datos en los archivos del bono"""
    try:
        terminales_con_datos = _terminales_disponibles_bono(nombre_bono)

        if terminales_con_datos is None:
            return jsonify({'success': False, 'message': 'Bono no encontrado'})

        return jsonify({
            'success': True,
            'terminales': sorted(list(terminales_con_datos))
        })
        
    except Exception as e:
        return error_interno(e)


def _maquina_para_registro(data):
    """Campos de la máquina para carros_registro, a partir de lo que manda engastado.

    Nombre y matrícula van copiados a propósito, como en ensayos_traccion: el
    report tiene que seguir diciendo qué máquina fue aunque luego se renombre o
    se dé de baja. Un fallo aquí no puede impedir guardar el progreso.
    """
    maquina_id = str(data.get('maquina_id') or '').strip()
    if not maquina_id:
        return {}
    origen = data.get('maquina_origen')
    campos = {'maquina_id': maquina_id,
              'maquina_origen': origen if origen in ('rfid', 'pantalla', 'sin_confirmar') else 'pantalla'}
    try:
        fila = MaquinaRepository(db).obtener_identificacion(maquina_id)
        if fila:
            campos['maquina_nombre'] = fila['nombre']
            campos['maquina_matricula'] = fila['matricula'] or ''
        # Con la original en calibración se engasta con la sustituta: el report
        # lleva su matrícula, y que se confirmó en pantalla (no tiene etiqueta).
        from app import calibracion
        with db.engine.connect() as conn:
            sustituta = calibracion.para_registro(conn, maquina_id)
        if sustituta:
            campos['maquina_matricula'] = sustituta
            campos['maquina_origen'] = 'sustituta'
    except Exception:
        current_app.logger.exception('No se pudo identificar la máquina %s para el report', maquina_id)
    return campos


@bp.route('/api/bonos/<path:nombre_bono>/progreso', methods=['POST'])
def api_bonos_progreso_post(nombre_bono):
    """Guardar progreso de un terminal/carro en un bono"""
    try:
        data = request.get_json()
        terminal = data.get('terminal')
        carro = data.get('carro')
        terminales_proyecto = data.get('terminales_proyecto', [])
        operario = (data.get('operario') or '').strip()
        maquina_registro = _maquina_para_registro(data)

        if not terminal or not (carro or isinstance(carro, int)):
            return jsonify({
                'success': False,
                'message': 'Se requiere terminal y carro'
            })
        
        progreso_path = _ruta_progreso_bono(nombre_bono)

        with _obtener_lock_progreso(nombre_bono):
            # Cargar progreso existente
            if os.path.exists(progreso_path):
                with open(progreso_path, 'r', encoding='utf-8') as f:
                    progreso = json.load(f)
            else:
                progreso = {}

            # Inicializar estructura para este terminal si no existe
            if terminal not in progreso:
                progreso[terminal] = {
                    'estado': 'en_proceso',
                    'carros_completados': [],
                    'fecha_inicio': _ahora_iso(),
                    'fecha_ultima_actualizacion': _ahora_iso()
                }

            # Guardar operario si se envió
            if operario:
                progreso[terminal]['operario'] = operario

            # Agregar carro a completados si no está ya
            if carro not in progreso[terminal]['carros_completados']:
                progreso[terminal]['carros_completados'].append(carro)

            # Registrar fecha/operario exactos de finalización de ESTE carro
            # (para el report de trazabilidad por carro). Idempotente por carro_key.
            registro = progreso[terminal].get('carros_registro', {})
            registro[str(carro)] = {
                **_operario_para_registro(operario or progreso[terminal].get('operario', '')),
                'fecha': _ahora_iso(),
                **maquina_registro
            }
            progreso[terminal]['carros_registro'] = registro

            # Limpiar de carros_con_pendientes si estaba anotado ahí
            carros_pend = progreso[terminal].get('carros_con_pendientes', {})
            carros_pend.pop(str(carro), None)
            progreso[terminal]['carros_con_pendientes'] = carros_pend

            # Actualizar fecha
            progreso[terminal]['fecha_ultima_actualizacion'] = _ahora_iso()

            # Marcar como completado si ya no hay más carros pendientes
            # Nota: necesitaríamos saber el total de carros del bono, por ahora solo marcamos como en_proceso

            _escribir_progreso_atomico(progreso_path, progreso)

        return jsonify({
            'success': True,
            'message': f'Progreso guardado para terminal {terminal}, carro {carro}',
            'progreso_actual': progreso[terminal]
        })
        
    except Exception as e:
        return error_interno(e, 'Error al guardar progreso')

@bp.route('/api/bonos/<path:nombre_bono>/progreso/parcial', methods=['POST'])
def api_bonos_progreso_parcial(nombre_bono):
    """Guardar progreso parcial de un carro (cancelado a mitad, con paquetes saltados)"""
    try:
        data = request.get_json()
        terminal = data.get('terminal')
        carro = data.get('carro')
        paquetes_saltados = data.get('paquetes_saltados', [])
        paquetes_hechos = data.get('paquetes_hechos', 0)
        operario = (data.get('operario') or '').strip()
        maquina_registro = _maquina_para_registro(data)

        if not terminal:
            return jsonify({'success': False, 'message': 'Se requiere terminal'})

        progreso_path = _ruta_progreso_bono(nombre_bono)

        with _obtener_lock_progreso(nombre_bono):
            if os.path.exists(progreso_path):
                with open(progreso_path, 'r', encoding='utf-8') as f:
                    progreso = json.load(f)
            else:
                progreso = {}

            if terminal not in progreso:
                progreso[terminal] = {
                    'estado': 'en_proceso',
                    'carros_completados': [],
                    'fecha_inicio': _ahora_iso(),
                    'fecha_ultima_actualizacion': _ahora_iso()
                }

            # Guardar operario si se envió
            if operario:
                progreso[terminal]['operario'] = operario

            # Guardar paquetes saltados por carro
            if 'paquetes_saltados_por_carro' not in progreso[terminal]:
                progreso[terminal]['paquetes_saltados_por_carro'] = {}

            carro_key = str(carro) if carro is not None else 'sin_carro'

            paquetes_pendientes = data.get('paquetes_pendientes', paquetes_saltados)  # alias

            if paquetes_pendientes:
                # Hay paquetes pendientes: guardar en carros_con_pendientes (carro NO completado)
                if 'carros_con_pendientes' not in progreso[terminal]:
                    progreso[terminal]['carros_con_pendientes'] = {}
                progreso[terminal]['carros_con_pendientes'][carro_key] = {
                    'paquetes': paquetes_pendientes,
                    'fecha': _ahora_iso()
                }
            else:
                # Sin pendientes: marcar como completado y limpiar cualquier entrada previa
                if 'carros_con_pendientes' in progreso[terminal]:
                    progreso[terminal]['carros_con_pendientes'].pop(carro_key, None)
                if carro is not None and carro not in progreso[terminal]['carros_completados']:
                    progreso[terminal]['carros_completados'].append(carro)
                # Registrar fecha/operario exactos de finalización de este carro
                if carro is not None:
                    registro = progreso[terminal].get('carros_registro', {})
                    registro[carro_key] = {
                        **_operario_para_registro(operario or progreso[terminal].get('operario', '')),
                        'fecha': _ahora_iso(),
                        **maquina_registro
                    }
                    progreso[terminal]['carros_registro'] = registro

            progreso[terminal]['paquetes_saltados_por_carro'][carro_key] = {
                'paquetes_hechos': paquetes_hechos,
                'saltados': paquetes_saltados,
                'fecha': _ahora_iso()
            }
            progreso[terminal]['fecha_ultima_actualizacion'] = _ahora_iso()

            _escribir_progreso_atomico(progreso_path, progreso)

        return jsonify({
            'success': True,
            'message': f'{paquetes_hechos} paquetes hechos, {len(paquetes_saltados)} saltados guardados para carro {carro}'
        })

    except Exception as e:
        return error_interno(e)


def _terminales_por_bulto_archivo(archivo):
    """{bulto: terminales} del Excel de la orden (ver app/caja_carro.py)."""
    from app import caja_carro
    filepath = os.path.join(current_app.config['UPLOAD_FOLDER'], archivo)
    if not archivo or not os.path.exists(filepath):
        return {}
    df = leer_excel_cacheado(filepath)
    with db.engine.connect() as conn:
        config = conn.execute(text(
            "SELECT series_activas FROM agrupacion_series_config WHERE archivo_excel = :a"
        ), {'a': archivo}).fetchall()
        manuales = caja_carro.agrupaciones_manuales(conn, archivo)
    agrupar = True if not config else bool(config[0][0])
    return caja_carro.terminales_por_bulto(df, agrupar_series=agrupar, manuales=manuales)


@bp.route('/api/bonos/<path:nombre_bono>/devolucion', methods=['POST'])
def api_bonos_devolucion(nombre_bono):
    """Devolver un grupo de paquetes: apunta los hechos y dice cuáles van a la caja.

    Body: terminal, carro, archivo, orden_id, hechos (claves que este terminal
    acaba de hacer), devolver (claves que lleva de vuelta).
    Respuesta: destinos {clave: 'caja'|'carro'}. Si algo falla, todo al carro:
    la devolución no puede pararse por esto.
    """
    from app import caja_carro
    data = request.get_json(silent=True) or {}
    terminal = str(data.get('terminal') or '').strip()
    carro = data.get('carro')
    devolver = [str(c) for c in (data.get('devolver') or []) if c]
    hechos = [str(c) for c in (data.get('hechos') or []) if c]
    todo_carro = {c: caja_carro.CARRO for c in devolver}
    if not terminal or carro in (None, ''):
        return jsonify({'success': False, 'destinos': todo_carro,
                        'message': 'Se requiere terminal y carro'})
    carro_key = str(carro)

    # 1. Apuntar lo hecho. Va primero y aparte: aunque luego falle el cálculo,
    #    otro puesto tiene que poder contar con esto.
    try:
        progreso_path = _ruta_progreso_bono(nombre_bono)
        with _obtener_lock_progreso(nombre_bono):
            progreso = {}
            if os.path.exists(progreso_path):
                with open(progreso_path, 'r', encoding='utf-8') as f:
                    progreso = json.load(f)
            if hechos:
                caja_carro.apuntar_hechos(progreso, terminal, carro_key, hechos)
                _escribir_progreso_atomico(progreso_path, progreso)
    except Exception:
        current_app.logger.exception('No se pudieron apuntar los paquetes hechos de %s', nombre_bono)
        return jsonify({'success': False, 'destinos': todo_carro,
                        'message': 'No se ha podido guardar'})

    # 2. Decidir. `progreso` ya lleva lo de este grupo.
    try:
        codigo_corte = ''
        orden_id = str(data.get('orden_id') or '').strip()
        if orden_id:
            orden = OrdenRepository(db).obtener_orden(orden_id)
            codigo_corte = (orden or {}).get('codigo_corte') or ''
        with db.engine.connect() as conn:
            todo_al_carro, con_observacion = caja_carro.sin_caja_por_embalaje(conn, codigo_corte)
        if todo_al_carro:
            return jsonify({'success': True, 'destinos': todo_carro, 'motivo': 'reparto'})

        bultos = _terminales_por_bulto_archivo(str(data.get('archivo') or ''))
        todos = set().union(*bultos.values()) if bultos else set()
        trabajables = _terminales_trabajables(todos)
        destinos = caja_carro.destinos(
            [c for c in devolver if c in hechos], bultos, progreso, carro_key,
            trabajable=lambda t: t in trabajables, terminal_actual=terminal)
        resultado = {}
        for c in devolver:
            d = destinos.get(c, caja_carro.CARRO)
            resultado[c] = caja_carro.CARRO if c in con_observacion else d
        return jsonify({'success': True, 'destinos': resultado})
    except Exception:
        current_app.logger.exception('No se pudo decidir la caja de la devolución de %s', nombre_bono)
        return jsonify({'success': True, 'destinos': todo_carro})


@bp.route('/api/bonos/<path:nombre_bono>/progreso/estado', methods=['POST'])
def api_bonos_progreso_estado(nombre_bono):
    """Actualizar solo el estado de un terminal (en_proceso / completado)"""
    try:
        data = request.get_json()
        terminal = data.get('terminal')
        estado = data.get('estado')  # 'en_proceso' o 'completado'
        operario = (data.get('operario') or '').strip()

        if not terminal or estado not in ('en_proceso', 'completado'):
            return jsonify({'success': False, 'message': 'Parámetros inválidos'})

        progreso_path = _ruta_progreso_bono(nombre_bono)

        with _obtener_lock_progreso(nombre_bono):
            if os.path.exists(progreso_path):
                with open(progreso_path, 'r', encoding='utf-8') as f:
                    progreso = json.load(f)
            else:
                progreso = {}

            if terminal not in progreso:
                progreso[terminal] = {
                    'estado': estado,
                    'carros_completados': [],
                    'fecha_inicio': _ahora_iso(),
                    'fecha_ultima_actualizacion': _ahora_iso()
                }
            else:
                progreso[terminal]['estado'] = estado
                progreso[terminal]['fecha_ultima_actualizacion'] = _ahora_iso()

            if operario:
                progreso[terminal]['operario'] = operario

            _escribir_progreso_atomico(progreso_path, progreso)

        # Fuera del lock: _bono_finalizado relee el fichero y toca la BD.
        liberados = _liberar_si_finalizado(nombre_bono) if estado == 'completado' else []

        return jsonify({'success': True, 'terminal': terminal, 'estado': estado,
                        'carros_liberados': liberados})

    except Exception as e:
        return error_interno(e)


@bp.route('/api/bonos/<path:nombre_bono>/progreso-por-carro', methods=['GET'])
def api_bonos_progreso_por_carro(nombre_bono):
    """Progreso agrupado por carro: {carro_id: {terminales_completados: [...]}}"""
    try:
        progreso = leer_progreso(nombre_bono)

        por_carro = {}
        for terminal, data in progreso.items():
            for carro in (data.get('carros_completados') or []):
                carro_key = str(carro)
                if carro_key not in por_carro:
                    por_carro[carro_key] = {'terminales_completados': []}
                por_carro[carro_key]['terminales_completados'].append(terminal)

        return jsonify({'success': True, 'progreso_por_carro': por_carro})

    except Exception as e:
        return error_interno(e)


def _lados_por_terminal_archivo(archivo: str):
    """
    Cuenta los lados de cable de cada terminal de un archivo Excel, separando los
    que se engastan aquí de los que llevan '*' en su elemento (no se engastan en
    esta área). Los terminales vacíos/'S/T' no cuentan en ninguno de los dos.

    Devuelve {TERMINAL_UPPER: {'colocados': n, 'paneles': m}}, o None si el Excel
    no se ha podido leer (distinto de un Excel leído que no tiene terminales).
    """
    upload_folder = current_app.config['UPLOAD_FOLDER']
    mgr = ExcelManager(upload_folder)
    if not mgr.cargar_excel_directo(archivo):
        return None
    df = mgr.current_df
    if df is None:
        return None

    def _valido(t):
        return t and t not in ('NAN', 'S/T', '')

    cont = {}
    for _, row in df.iterrows():
        # Ignorar filas auxiliares (sin Cod. cable o sin Sección) — igual que el engastado
        cod = str(row.get('Cod. cable', '')).strip()
        if cod == '' or cod.lower() == 'nan':
            continue
        sec_raw = row.get('Sección', row.get('Seccion', ''))
        sec = str(sec_raw).strip()
        if sec == '' or sec.lower() == 'nan':
            continue

        de_t   = str(row.get('De Terminal', '')).strip().upper()
        para_t = str(row.get('Para Terminal', '')).strip().upper()
        de_np   = str(row.get('De Elemento', '')).strip().endswith('*')
        para_np = str(row.get('Para Elemento', '')).strip().endswith('*')

        for terminal, no_poner in ((de_t, de_np), (para_t, para_np)):
            if _valido(terminal):
                lados = cont.setdefault(terminal, {'colocados': 0, 'paneles': 0})
                lados['paneles' if no_poner else 'colocados'] += 1

    return cont


def _crimps_por_terminal_archivo(archivo: str) -> dict:
    """
    Calcula el nº de crimps (terminales a engastar) por terminal de un archivo Excel,
    usando EXACTAMENTE la misma lógica que la vista de engastado
    (excel_manager.agrupar_por_cable_elemento): cada lado sin '*' = 1 crimp; si el
    terminal está en ambos lados de la fila sin '*' = 2 crimps. Los lados con '*'
    (terminal no se engasta) o terminales vacíos/'S/T' no cuentan.

    Devuelve {TERMINAL_UPPER: num_crimps}. Esto refleja el trabajo REAL del operario,
    a diferencia del antiguo cálculo que solo miraba 'De Terminal' y descartaba los
    grupos cuyo terminal estaba en el lado 'Para' (de_terminal vacío/S/T).
    """
    lados = _lados_por_terminal_archivo(archivo) or {}
    return {t: n['colocados'] for t, n in lados.items() if n['colocados'] > 0}


@bp.route('/api/bonos/<path:nombre_bono>/progreso-ponderado', methods=['GET'])
def api_bonos_progreso_ponderado(nombre_bono):
    """
    Progreso ponderado del bono usando num_terminales como peso.
    Devuelve:
      - peso_total_bono, peso_completado_bono, porcentaje_bono
      - terminales: lista con peso_total, peso_completado, porcentaje, estado por terminal
      - progreso_por_carro: {carro_id: {peso_total, peso_completado, porcentaje, terminales_completados}}
    """
    try:
        bono_repo = BonoRepository(db)
        orden_repo = OrdenRepository(db)

        bono = bono_repo.obtener_bono_por_nombre(nombre_bono)
        if not bono:
            return jsonify({'success': False, 'message': 'Bono no encontrado'})

        ordenes = orden_repo.obtener_ordenes_por_bono(bono['id'])

        # Construir pesos: {terminal: {str(carro_numero): peso_acumulado}}
        pesos_terminal_carro = {}
        _cache_crimps = {}  # archivo -> {terminal: num_crimps}

        for idx, orden in enumerate(ordenes):
            archivo = orden.get('archivo_excel')
            if not archivo:
                continue
            carro_key = str((orden.get('carro_numero') or idx + 1) if bono.get('numeracion_carros') == 'fisica' else idx + 1)

            # Crimps por terminal con la MISMA lógica que ve el operario (De+Para, sin '*')
            if archivo not in _cache_crimps:
                _cache_crimps[archivo] = _crimps_por_terminal_archivo(archivo)

            for terminal, peso in _cache_crimps[archivo].items():
                if not terminal:
                    continue
                if terminal not in pesos_terminal_carro:
                    pesos_terminal_carro[terminal] = {}
                pesos_terminal_carro[terminal][carro_key] = (
                    pesos_terminal_carro[terminal].get(carro_key, 0) + int(peso or 0)
                )

        # Leer progreso guardado
        progreso = leer_progreso(nombre_bono)

        # Calcular métricas por terminal
        resumen_terminales = []
        peso_total_bono = 0
        peso_completado_bono = 0

        for terminal, pesos_por_carro in sorted(pesos_terminal_carro.items()):
            peso_total_terminal = sum(pesos_por_carro.values())
            prog_t = progreso.get(terminal, {})
            carros_completados = [str(c) for c in (prog_t.get('carros_completados') or [])]
            tiene_pendientes = bool(prog_t.get('carros_con_pendientes'))
            estado_guardado = prog_t.get('estado')

            peso_completado_terminal = sum(
                pesos_por_carro.get(carro_id, 0) for carro_id in carros_completados
            )
            # Red de seguridad: si el operario marcó el terminal como 'completado',
            # contar todo su peso aunque el mapeo de carros no cuadre perfectamente.
            if estado_guardado == 'completado':
                peso_completado_terminal = peso_total_terminal

            peso_total_bono += peso_total_terminal
            peso_completado_bono += peso_completado_terminal

            if peso_total_terminal > 0 and peso_completado_terminal >= peso_total_terminal:
                estado = 'completado'
            elif peso_completado_terminal > 0 or tiene_pendientes:
                estado = 'en_proceso'
            else:
                estado = 'pendiente'

            resumen_terminales.append({
                'terminal': terminal,
                'peso_total': peso_total_terminal,
                'peso_completado': peso_completado_terminal,
                'porcentaje': round(peso_completado_terminal / peso_total_terminal * 100, 1) if peso_total_terminal > 0 else 0,
                'estado': estado,
                'carros_completados': carros_completados,
                'tiene_pendientes': tiene_pendientes,
                'pesos_por_carro': pesos_por_carro
            })

        porcentaje_bono = round(peso_completado_bono / peso_total_bono * 100, 1) if peso_total_bono > 0 else 0

        # Calcular progreso ponderado por carro
        # Usar las claves de pesos_terminal_carro (ya incluye fallback sintético idx+1)
        carros_unicos = set()
        for pesos in pesos_terminal_carro.values():
            carros_unicos.update(pesos.keys())
        carros_data = {}
        for carro_key in sorted(carros_unicos):
            peso_carro_total = sum(pesos.get(carro_key, 0) for pesos in pesos_terminal_carro.values())
            peso_carro_completado = 0
            terminales_completados = []
            for terminal, pesos in pesos_terminal_carro.items():
                prog_t = progreso.get(terminal, {})
                ccs = [str(c) for c in (prog_t.get('carros_completados') or [])]
                # Cuenta el carro como hecho si está en carros_completados, o si el
                # terminal entero está marcado como 'completado' (red de seguridad).
                if carro_key in ccs or prog_t.get('estado') == 'completado':
                    peso_carro_completado += pesos.get(carro_key, 0)
                    if terminal not in terminales_completados:
                        terminales_completados.append(terminal)
            carros_data[carro_key] = {
                'peso_total': peso_carro_total,
                'peso_completado': peso_carro_completado,
                'porcentaje': round(peso_carro_completado / peso_carro_total * 100, 1) if peso_carro_total > 0 else 0,
                'terminales_completados': terminales_completados
            }

        return jsonify({
            'success': True,
            'peso_total_bono': peso_total_bono,
            'peso_completado_bono': peso_completado_bono,
            'porcentaje_bono': porcentaje_bono,
            'terminales': resumen_terminales,
            'progreso_por_carro': carros_data
        })

    except Exception as e:
        return error_interno(e)
