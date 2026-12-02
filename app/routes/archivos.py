"""
Archivos Excel de cortes y códigos de barras asociados.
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
import tempfile
import traceback
from datetime import datetime
import pandas as pd

from repositories.proyecto_repository import ProyectoRepository
from repositories.orden_repository import OrdenRepository
from repositories.codigo_corte_repository import CodigoCorteRepository
from repositories.bono_repository import BonoRepository, CarroRepository
from repositories.puesto_repository import PuestoRepository
from repositories.maquina_repository import MaquinaRepository
from repositories.sesion_trabajo_repository import SesionTrabajoRepository
from app.excel_manager import ExcelManager, validar_excel_columnas, invalidar_cache_excel
from app.ficheros import reemplazar_con_reintento
from app.auth import (
    requiere_pin_admin,
    proteccion_activa,
    sesion_admin_valida,
    marcar_sesion_admin,
    cerrar_sesion_admin,
)
from app.routes.base import (
    bp, db, error_interno, allowed_file, _ruta_upload_segura,
    _ahora_iso, _detectar_hoja, _es_error_nombre_bono_duplicado,
)
from app.routes.etiquetas import regenerar_etiquetas_con_resumen, texto_resumen_etiquetas
from app.mangueras_editor import transferir_preparacion_edicion
from app.routes.engastado_propuestas import heredar_bloqueos


def _guardar_excel_migrado(filepath, contenido, respaldo):
    """Reemplaza el Excel de forma atómica y conserva el fichero que se iba a sobrescribir."""
    respaldo_path = filepath + '.backup_mangueras_ed_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    temporal = None
    try:
        with open(respaldo_path, 'xb') as fichero:
            fichero.write(respaldo)
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(filepath), delete=False) as fichero:
            temporal = fichero.name
            fichero.write(contenido)
            fichero.flush()
            os.fsync(fichero.fileno())
        reemplazar_con_reintento(temporal, filepath)
        temporal = None
        invalidar_cache_excel(filepath)
        return os.path.basename(respaldo_path)
    except Exception:
        if os.path.exists(respaldo_path):
            os.unlink(respaldo_path)
        raise
    finally:
        if temporal and os.path.exists(temporal):
            os.unlink(temporal)


def _mensaje_engastado_heredado(resumen):
    if not resumen['heredados'] and not resumen['no_heredados']:
        return ''
    mensaje = f" Terminales que no se ponen heredados: {resumen['heredados']}."
    if resumen['no_heredados']:
        mensaje += (f" {resumen['no_heredados']} no se encontraron en la ED nueva: "
                    "revisa Propuestas de engastado.")
    return mensaje


def _heredar_etiquetas_edicion(archivo_anterior, archivo, filepath):
    """Etiquetas de una ED nueva con lo hecho a mano en la anterior.

    Solo si la anterior tenía etiquetas: hereda si agrupa series o no y sus
    reagrupaciones manuales, y compara con ella. Si la ED nueva ya tenía
    etiquetas propias, no se tocan (alguien ya trabajó sobre ellas).
    """
    with db.engine.begin() as conn:
        tiene_anterior = conn.execute(text(
            "SELECT COUNT(*) FROM etiquetas_elementos WHERE archivo_excel = :a"
        ), {'a': archivo_anterior}).scalar()
        tiene_nueva = conn.execute(text(
            "SELECT COUNT(*) FROM etiquetas_elementos WHERE archivo_excel = :a"
        ), {'a': archivo}).scalar()
        if not tiene_anterior or tiene_nueva:
            return None
        series = conn.execute(text(
            "SELECT series_activas FROM agrupacion_series_config WHERE archivo_excel = :a"
        ), {'a': archivo_anterior}).fetchone()
        if series is not None:
            conn.execute(text(
                "DELETE FROM agrupacion_series_config WHERE archivo_excel = :a"
            ), {'a': archivo})
            conn.execute(text(
                "INSERT INTO agrupacion_series_config (archivo_excel, series_activas) "
                "VALUES (:a, :s)"
            ), {'a': archivo, 's': series[0]})
    return regenerar_etiquetas_con_resumen(archivo, filepath, heredar_de=archivo_anterior)


# ==================== CÓDIGOS DE CORTES ====================

@bp.route('/api/codigos', methods=['GET'])
def api_obtener_codigos():
    """Obtener códigos de cortes"""
    try:
        codigo_repo = CodigoCorteRepository(db)
        codigos = codigo_repo.obtener_todos_codigos()
        
        return jsonify({
            'success': True,
            'codigos': codigos
        })
    except Exception as e:
        return error_interno(e)


@bp.route('/api/codigos/<codigo>', methods=['GET'])
def api_obtener_codigo(codigo):
    """Obtener información de un código específico"""
    try:
        codigo_repo = CodigoCorteRepository(db)
        codigo_info = codigo_repo.obtener_codigo(codigo)
        
        if codigo_info:
            return jsonify({
                'success': True,
                'codigo': codigo_info
            })
        else:
            return jsonify({
                'success': False,
                'error': 'Código no encontrado'
            }), 404
            
    except Exception as e:
        return error_interno(e)


# ==================== GESTIÓN DE ARCHIVOS EXCEL ====================

@bp.route('/api/upload', methods=['POST'])
@requiere_pin_admin
def upload_file():
    """Subir archivo Excel"""
    try:
        # Verificar que se envió un archivo
        if 'file' not in request.files:
            return jsonify({
                'success': False,
                'message': 'No se encontró archivo'
            }), 400
        
        file = request.files['file']
        
        # Verificar que se seleccionó un archivo
        if file.filename == '':
            return jsonify({
                'success': False,
                'message': 'No se seleccionó archivo'
            }), 400
        
        # Verificar extensión permitida
        if file and allowed_file(file.filename):
            filename = secure_filename(file.filename)
            
            # Crear carpeta de uploads si no existe
            upload_folder = current_app.config['UPLOAD_FOLDER']
            os.makedirs(upload_folder, exist_ok=True)
            
            filepath = os.path.join(upload_folder, filename)
            contenido_anterior = None
            if os.path.isfile(filepath):
                with open(filepath, 'rb') as anterior:
                    contenido_anterior = anterior.read()
            contenido_subido = file.read()
            preparacion_migrada = {'heredadas': 0, 'avisos': 0, 'ambiguas': 0}
            engastado_heredado = {'heredados': 0, 'no_heredados': 0}
            registrar_engastado = lambda: None
            contenido_final = contenido_subido
            if (contenido_anterior and filename.lower().endswith(('.xlsx', '.xlsm'))):
                try:
                    contenido_migrado, preparacion_migrada = transferir_preparacion_edicion(
                        contenido_anterior, filename, contenido_subido, filename)
                    contenido_final, engastado_heredado, registrar_engastado = heredar_bloqueos(
                        filename, filename, contenido_migrado.getvalue(), filename)
                except Exception as error_migracion:
                    return jsonify({
                        'success': False,
                        'message': 'No se sustituyó el Excel: no se pudo analizar y conservar '
                                   f'la preparación anterior ({error_migracion}).',
                    }), 400
            if contenido_final != contenido_subido and contenido_anterior:
                respaldo_migracion = _guardar_excel_migrado(
                    filepath, contenido_final, contenido_anterior)
            else:
                file.stream.seek(0)
                file.save(filepath)
                invalidar_cache_excel(filepath)
                respaldo_migracion = None
            registrar_engastado()

            # Validar columnas de mangueras
            validacion = validar_excel_columnas(filepath)

            # Leer nombres de hojas y buscar patrón CODIGO_EDICION (ej: H0457486_ED04)
            hoja_codigo = None
            codigo_extraido = None
            edicion_extraida = None
            try:
                # with: sin cerrarlo, el Excel se queda abierto hasta que pase
                # el recolector y en Windows no se puede sustituir ni borrar.
                with pd.ExcelFile(filepath) as xl:
                    hojas = list(xl.sheet_names)
                import re as _re
                for sheet in hojas:
                    m = _re.match(r'^([A-Za-z0-9]+)_([A-Za-z0-9]+)$', sheet.strip())
                    if m:
                        hoja_codigo = sheet.strip()
                        codigo_extraido = m.group(1).upper()
                        edicion_extraida = m.group(2).upper()
                        break
            except Exception:
                pass

            # Regenerar etiquetas si este archivo ya tenía registros en la BD
            etiquetas_regeneradas = False
            etiquetas_total = 0
            resumen_etiquetas = None
            try:
                with db.engine.connect() as conn:
                    count = conn.execute(
                        text("SELECT COUNT(*) FROM etiquetas_elementos WHERE archivo_excel = :a"),
                        {'a': filename}
                    ).scalar()
                if count and count > 0:
                    resumen_etiquetas = regenerar_etiquetas_con_resumen(filename, filepath)
                    etiquetas_regeneradas = True
                    etiquetas_total = resumen_etiquetas['total']
            except Exception as _e:
                print(f"No se pudieron regenerar etiquetas tras subida: {_e}")

            return jsonify({
                'success': True,
                'message': 'Archivo subido correctamente',
                'filename': filename,
                'hoja_codigo': hoja_codigo,
                'codigo': codigo_extraido,
                'edicion': edicion_extraida,
                'etiquetas_regeneradas': etiquetas_regeneradas,
                'etiquetas_total': etiquetas_total,
                'etiquetas_resumen': resumen_etiquetas,
                'etiquetas_texto': texto_resumen_etiquetas(resumen_etiquetas),
                'validacion': validacion,
                'preparacion_migrada': preparacion_migrada,
                'engastado_heredado': engastado_heredado,
                'respaldo_preparacion': respaldo_migracion,
            })
        else:
            return jsonify({
                'success': False,
                'message': 'Tipo de archivo no permitido. Solo .xlsx y .xls'
            }), 400
            
    except Exception as e:
        return error_interno(e, 'Error al subir archivo')


@bp.route('/api/list_files', methods=['GET'])
def list_files():
    """Listar archivos Excel en la carpeta de uploads.

    ?solo_asignados=1 deja solo los que tienen un código de corte: una ED que
    otra ha sustituido se queda sin código, y en Etiquetas solo confundiría.
    Admin pide la lista entera, porque ahí se asigna la ED recién subida.
    """
    try:
        upload_folder = current_app.config['UPLOAD_FOLDER']

        if not os.path.exists(upload_folder):
            return jsonify({'success': True, 'files': []})

        asignados = None
        if request.args.get('solo_asignados') == '1':
            with db.engine.connect() as conn:
                asignados = {fila[0] for fila in conn.execute(text(
                    "SELECT DISTINCT archivo_excel FROM codigos_cortes WHERE activo = 1"))}

        files = []
        for filename in os.listdir(upload_folder):
            if allowed_file(filename) and (asignados is None or filename in asignados):
                filepath = os.path.join(upload_folder, filename)
                file_size = os.path.getsize(filepath)
                
                # Formatear tamaño
                if file_size < 1024:
                    size_str = f"{file_size} B"
                elif file_size < 1024 * 1024:
                    size_str = f"{file_size / 1024:.1f} KB"
                else:
                    size_str = f"{file_size / (1024 * 1024):.1f} MB"
                
                files.append({
                    'nombre': filename,
                    'tamano': size_str
                })
        
        return jsonify({
            'success': True,
            'files': files
        })
    except Exception as e:
        return error_interno(e, 'Error al listar archivos')


@bp.route('/api/add_corte', methods=['POST'])
@requiere_pin_admin
def add_corte():
    """Agregar nuevo corte de cable (asociar código de barras con archivo)"""
    try:
        data = request.get_json()
        
        codigo_barras = data.get('codigo_barras', '').strip().upper()
        archivo = data.get('archivo', '').strip()
        descripcion = data.get('descripcion', '').strip()
        proyecto = data.get('proyecto', '').strip()
        forzar = data.get('forzar', False)

        if not codigo_barras or not archivo:
            return jsonify({
                'success': False,
                'message': 'Código de barras y archivo son obligatorios'
            }), 400

        # Verificar que el archivo existe (y que el nombre no se sale de la carpeta)
        filepath = _ruta_upload_segura(archivo)
        if not filepath or not os.path.exists(filepath):
            return jsonify({
                'success': False,
                'message': f'El archivo "{archivo}" no existe'
            }), 400

        # Agregar código a la base de datos
        codigo_repo = CodigoCorteRepository(db)

        # Verificar si ya existe; si no se fuerza, avisar al frontend
        existe = codigo_repo.obtener_codigo(codigo_barras)
        if existe and not forzar:
            return jsonify({
                'success': False,
                'ya_existe': True,
                'message': f'El código {codigo_barras} ya está asociado al archivo "{existe["archivo_excel"]}". ¿Deseas sobreescribirlo?'
            }), 409

        preparacion_migrada = {'heredadas': 0, 'avisos': 0, 'ambiguas': 0}
        engastado_heredado = {'heredados': 0, 'no_heredados': 0}
        respaldo_preparacion = None
        resumen_etiquetas = None
        archivo_anterior = existe.get('archivo_excel') if existe else None
        if (existe and forzar and archivo_anterior and archivo_anterior != archivo
                and archivo_anterior.lower().endswith(('.xlsx', '.xlsm'))
                and archivo.lower().endswith(('.xlsx', '.xlsm'))):
            ruta_anterior = _ruta_upload_segura(archivo_anterior)
            if ruta_anterior and os.path.isfile(ruta_anterior):
                with open(ruta_anterior, 'rb') as fichero:
                    contenido_anterior = fichero.read()
                with open(filepath, 'rb') as fichero:
                    contenido_nuevo = fichero.read()
                contenido_migrado, preparacion_migrada = transferir_preparacion_edicion(
                    contenido_anterior, archivo_anterior, contenido_nuevo, archivo)
                contenido_final, engastado_heredado, registrar_engastado = heredar_bloqueos(
                    archivo_anterior, archivo, contenido_migrado.getvalue(), archivo)
                if contenido_final != contenido_nuevo:
                    respaldo_preparacion = _guardar_excel_migrado(
                        filepath, contenido_final, contenido_nuevo)
                registrar_engastado()
                resumen_etiquetas = _heredar_etiquetas_edicion(archivo_anterior, archivo, filepath)

        # Agregar/sobreescribir código
        success = codigo_repo.agregar_codigo(
            codigo=codigo_barras,
            archivo_excel=archivo,
            proyecto_nombre=proyecto or descripcion or None
        )
        
        if success:
            mensaje = 'Corte agregado correctamente'
            if preparacion_migrada['heredadas'] or preparacion_migrada['avisos']:
                mensaje += (f" Preparación heredada en {preparacion_migrada['heredadas']} mangueras; "
                            f"{preparacion_migrada['avisos']} con diferencias para revisar en Preparación de Mangueras.")
            mensaje += _mensaje_engastado_heredado(engastado_heredado)
            texto_etiquetas = texto_resumen_etiquetas(resumen_etiquetas)
            if texto_etiquetas:
                mensaje += ' ' + texto_etiquetas
            return jsonify({
                'success': True,
                'message': mensaje,
                'preparacion_migrada': preparacion_migrada,
                'engastado_heredado': engastado_heredado,
                'respaldo_preparacion': respaldo_preparacion,
                'etiquetas_resumen': resumen_etiquetas,
            })
        else:
            return jsonify({
                'success': False,
                'message': 'Error al agregar el corte'
            }), 500
            
    except Exception as e:
        return error_interno(e, 'Error al agregar corte')


@bp.route('/api/list_cortes', methods=['GET'])
@requiere_pin_admin
def list_cortes():
    """Listar todos los cortes registrados"""
    try:
        codigo_repo = CodigoCorteRepository(db)
        codigos = codigo_repo.obtener_todos_codigos()
        
        # Formatear para compatibilidad con el formato antiguo
        cortes = []
        for codigo in codigos:
            cortes.append({
                'codigo': codigo['codigo'],
                'codigo_barras': codigo['codigo'],
                'archivo': codigo['archivo_excel'],
                'descripcion': codigo.get('proyecto_nombre', ''),
                'proyecto': codigo.get('proyecto_nombre', '')
            })
        
        return jsonify({
            'success': True,
            'cortes': cortes
        })
    except Exception as e:
        return error_interno(e, 'Error al listar cortes')


# Alias para compatibilidad con el frontend
@bp.route('/api/codigos_cortes/listar', methods=['GET'])
def api_listar_codigos_alias():
    """Alias para listar códigos de corte (compatibilidad)"""
    try:
        codigo_repo = CodigoCorteRepository(db)
        codigos = codigo_repo.obtener_todos_codigos()
        
        # Formatear códigos para el select
        codigos_formateados = []
        for codigo in codigos:
            codigos_formateados.append({
                'codigo': codigo['codigo'],
                'descripcion': codigo.get('proyecto_nombre', ''),
                'proyecto': codigo.get('proyecto_nombre', ''),
                'archivo': codigo['archivo_excel']
            })
        
        return jsonify({
            'success': True,
            'codigos': codigos_formateados
        })
    except Exception as e:
        return error_interno(e, 'Error al listar códigos')


@bp.route('/api/delete_corte', methods=['POST'])
@requiere_pin_admin
def delete_corte():
    """Eliminar corte de cable"""
    try:
        data = request.get_json()
        codigo_barras = data.get('codigo_barras', '').strip().upper()
        
        if not codigo_barras:
            return jsonify({
                'success': False,
                'message': 'Código de barras vacío'
            }), 400
        
        codigo_repo = CodigoCorteRepository(db)
        
        if codigo_repo.desactivar_codigo(codigo_barras):
            return jsonify({
                'success': True,
                'message': 'Corte eliminado correctamente'
            })
        else:
            return jsonify({
                'success': False,
                'message': 'Código de barras no encontrado'
            }), 404
            
    except Exception as e:
        return error_interno(e, 'Error al eliminar corte')


@bp.route('/api/delete_file', methods=['POST'])
@requiere_pin_admin
def delete_file():
    """Eliminar archivo Excel"""
    try:
        data = request.get_json()
        filename = data.get('filename', '').strip()
        
        if not filename:
            return jsonify({
                'success': False,
                'message': 'Nombre de archivo vacío'
            }), 400

        # Eliminar archivo físico
        filepath = _ruta_upload_segura(filename)
        if not filepath:
            return jsonify({
                'success': False,
                'message': 'Nombre de archivo no válido'
            }), 400

        if not os.path.exists(filepath):
            return jsonify({
                'success': False,
                'message': 'Archivo no encontrado'
            }), 404

        # Liberar el caché antes de borrar para que Windows suelte el handle
        invalidar_cache_excel(filepath)
        os.remove(filepath)
        
        # Desactivar todos los códigos asociados a este archivo
        codigo_repo = CodigoCorteRepository(db)
        codigos = codigo_repo.buscar_por_archivo(filename)
        for codigo in codigos:
            codigo_repo.desactivar_codigo(codigo['codigo'])
        
        return jsonify({
            'success': True,
            'message': 'Archivo eliminado correctamente'
        })
        
    except Exception as e:
        return error_interno(e, 'Error al eliminar archivo')
