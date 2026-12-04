"""
Etiquetas de elementos: generación, regeneración, HTML de impresión y búsqueda.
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
from datetime import datetime
import pandas as pd

from app.colisiones_etiquetas import detectar_colisiones, etiqueta_texto, sub_impreso, va_en_mazo

from repositories.proyecto_repository import ProyectoRepository
from repositories.orden_repository import OrdenRepository
from repositories.codigo_corte_repository import CodigoCorteRepository
from repositories.bono_repository import BonoRepository, CarroRepository
from repositories.puesto_repository import PuestoRepository
from repositories.maquina_repository import MaquinaRepository
from repositories.sesion_trabajo_repository import SesionTrabajoRepository
from app.excel_manager import ExcelManager, leer_excel_cacheado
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
from app.routes.cable_colores import _text_color_for_bg


# ==================== API DE ETIQUETAS ====================

@bp.route('/api/etiquetas/grupos_json', methods=['GET'])
def api_etiquetas_grupos_json():
    """Obtener grupos de etiquetas desde SQL"""
    try:
        # Leer desde base de datos SQLite
        query = """
            SELECT
                numero_etiqueta,
                cod_cable,
                elemento,
                descripcion,
                seccion,
                longitud,
                de_terminal,
                num_cables,
                num_terminales,
                archivo_excel,
                codigo_corte,
                grupo_serie,
                es_grupo_padre,
                sub_numero,
                COALESCE(es_padre_manual, 0),
                sub_etiqueta
            FROM etiquetas_elementos
            ORDER BY numero_etiqueta, sub_numero
        """
        
        with db.engine.connect() as conn:
            resultados = conn.execute(text(query)).fetchall()
        
        grupos = []
        for row in resultados:
            grupos.append({
                'numero_etiqueta': row[0],
                'cod_cable': row[1],
                'elemento': row[2],
                'descripcion': row[3],
                'seccion': row[4],
                'longitud': row[5],
                'de_terminal': row[6],
                'num_cables': row[7],
                'num_terminales': row[8],
                'archivo': row[9],
                'codigo_corte': row[10],
                'grupo_serie': row[11],
                'es_grupo_padre': row[12],
                'sub_numero': row[13],
                'es_padre_manual': row[14],
                'sub_etiqueta': row[15],
            })
        
        return jsonify({
            'success': True,
            'grupos': grupos,
            'total': len(grupos)
        })
    except Exception as e:
        # El JS comprueba response.ok antes de leer el JSON; un 500 lo
        # trataría como fallo de red, por eso se mantiene el código 200.
        return error_interno(e, 'Error al cargar etiquetas', status=200)


def _grupos_de_archivo(archivo):
    """Etiquetas guardadas de un archivo y su código de corte (None si no hay)."""
    query = """
        SELECT
            numero_etiqueta,
            cod_cable,
            elemento,
            descripcion,
            seccion,
            longitud,
            de_terminal,
            num_cables,
            num_terminales,
            archivo_excel,
            codigo_corte,
            grupo_serie,
            es_grupo_padre,
            sub_numero,
            COALESCE(es_padre_manual, 0),
            sub_etiqueta
        FROM etiquetas_elementos
        WHERE archivo_excel = :archivo
        ORDER BY numero_etiqueta, sub_numero
    """
    with db.engine.connect() as conn:
        resultados = conn.execute(text(query), {'archivo': archivo}).fetchall()

    grupos = []
    codigo_corte = None
    for row in resultados:
        if not codigo_corte:
            codigo_corte = row[10]
        grupos.append({
            'numero_etiqueta': row[0],
            'cod_cable': row[1],
            'elemento': row[2],
            'descripcion': row[3],
            'seccion': row[4],
            'longitud': row[5],
            'de_terminal': row[6],
            'num_cables': row[7],
            'num_terminales': row[8],
            'archivo': row[9],
            'codigo_corte': row[10],
            'grupo_serie': row[11],
            'es_grupo_padre': row[12],
            'sub_numero': row[13],
            'es_padre_manual': row[14],
            'sub_etiqueta': row[15],
        })
    return grupos, codigo_corte


@bp.route('/api/etiquetas/cargar_grupos', methods=['POST'])
def api_etiquetas_cargar_grupos():
    """Cargar grupos de etiquetas de un archivo específico"""
    try:
        data = request.get_json()
        archivo = data.get('archivo')
        
        if not archivo:
            return jsonify({
                'success': False,
                'message': 'Falta nombre de archivo'
            })
        
        # Primero: buscar si ya existen etiquetas en la BD
        query_check = """
            SELECT COUNT(*) FROM etiquetas_elementos
            WHERE archivo_excel = :archivo
        """
        
        with db.engine.connect() as conn:
            count = conn.execute(text(query_check), {'archivo': archivo}).scalar()
        
        # Si no existen, generarlas automáticamente usando la misma lógica que /api/etiquetas/regenerar
        if count == 0:
            print(f"📦 Generando etiquetas para {archivo}...")
            excel_path = _ruta_upload_segura(archivo)
            if not excel_path or not os.path.exists(excel_path):
                return jsonify({'success': False, 'message': f'Archivo no encontrado: {archivo}'})
            try:
                total = _regenerar_etiquetas_archivo(archivo, excel_path)
            except Exception as e:
                return error_interno(e, 'Error al generar etiquetas')
            print(f"✅ {total} etiquetas generadas y guardadas")
            # Caer al bloque de lectura de BD (count > 0 ahora)
        
        # Si ya existen, cargarlas de la BD
        grupos, codigo_corte = _grupos_de_archivo(archivo)

        return jsonify({
            'success': True,
            'grupos': grupos,
            'total': len(grupos),
            'codigo_corte': codigo_corte,
            'generadas': False
        })
        
    except Exception as e:
        return error_interno(e, 'Error al cargar grupos')


def _html_plancha(archivo, grupos, codigo_corte):
    """HTML de la plancha con los colores de cable guardados en BD."""
    color_map = {}
    text_color_map = {}
    try:
        with db.engine.connect() as _cc:
            _rows = _cc.execute(text("SELECT cod_cable, color_hex, color_texto FROM cable_colores")).fetchall()
            color_map = {r[0]: r[1] for r in _rows}
            text_color_map = {r[0]: r[2] for r in _rows if r[2]}
    except Exception:
        pass
    return generar_html_etiquetas_impresion(grupos, archivo, codigo_corte, color_map=color_map, text_color_map=text_color_map)


@bp.route('/api/impresora', methods=['GET'])
def api_impresora_get():
    from app import impresion_planchas as ip_
    return jsonify({'success': True, **ip_.leer_config(current_app.config['DATA_DIR'])})


@bp.route('/api/impresora', methods=['POST'])
@requiere_pin_admin
def api_impresora_set():
    from app import impresion_planchas as ip_
    data = request.get_json(silent=True) or {}
    try:
        ip = ip_.guardar_config(current_app.config['DATA_DIR'], data.get('ip', ''))
    except ip_.ErrorImpresion as e:
        return jsonify({'success': False, 'message': str(e)})
    return jsonify({'success': True, 'ip': ip})


@bp.route('/api/etiquetas/imprimir_plancha', methods=['POST'])
def api_etiquetas_imprimir_plancha():
    """Imprime la plancha completa en la impresora del servidor.

    Responde 200 con success=False y un motivo legible si algo falla, nunca 500.
    Con {"pdf": true} devuelve el PDF para descargarlo en vez de imprimir.
    """
    from app import impresion_planchas as ip_
    data = request.get_json(silent=True) or {}
    archivo = (data.get('archivo') or '').strip()
    grupos = data.get('grupos') or []
    if not archivo or not grupos:
        return jsonify({'success': False, 'message': 'Faltan datos requeridos (archivo, grupos)'}), 400
    try:
        html = _html_plancha(archivo, grupos, (data.get('codigo_corte') or '').strip())
        if data.get('pdf'):
            pdf = ip_.html_a_pdf(html)
            return send_file(io.BytesIO(pdf), mimetype='application/pdf',
                             as_attachment=True, download_name='plancha_etiquetas.pdf')
        ip = ip_.imprimir_plancha(html, current_app.config['DATA_DIR'])
        return jsonify({'success': True, 'message': f'Plancha enviada a la impresora ({ip}).'})
    except ip_.ErrorImpresion as e:
        return jsonify({'success': False, 'sin_impresora': 'configurada' in str(e), 'message': str(e)})
    except Exception as e:
        return error_interno(e, 'Error al imprimir la plancha', status=200)


@bp.route('/api/etiquetas/imprimir_archivo', methods=['POST'])
def api_etiquetas_imprimir_archivo():
    """Imprime en la impresora del servidor las etiquetas guardadas de un archivo.

    Para pantallas que no tienen la plancha cargada (preparación de mangueras):
    solo necesitan decir qué archivo. Responde 200 con success=False y un
    motivo legible si algo falla, nunca 500.
    """
    from app import impresion_planchas as ip_
    data = request.get_json(silent=True) or {}
    archivo = (data.get('archivo') or '').strip()
    if not archivo:
        return jsonify({'success': False, 'message': 'Falta el archivo.'}), 400
    try:
        grupos, codigo_corte = _grupos_de_archivo(archivo)
        if not grupos:
            return jsonify({'success': False,
                            'message': 'Este archivo todavía no tiene etiquetas generadas. '
                                       'Se generan al abrirlo en Etiquetas.'})
        html = _html_plancha(archivo, grupos, (codigo_corte or '').strip())
        ip = ip_.imprimir_plancha(html, current_app.config['DATA_DIR'])
        return jsonify({'success': True,
                        'message': f'{len(grupos)} etiquetas enviadas a la impresora ({ip}).'})
    except ip_.ErrorImpresion as e:
        return jsonify({'success': False, 'sin_impresora': 'configurada' in str(e), 'message': str(e)})
    except Exception as e:
        return error_interno(e, 'Error al imprimir las etiquetas', status=200)


@bp.route('/api/etiquetas/generar_html', methods=['POST'])
def generar_etiquetas_html():
    """Generar HTML de etiquetas para imprimir en impresora normal"""
    try:
        data = request.get_json()
        archivo = data.get('archivo', '').strip()
        grupos = data.get('grupos', [])
        codigo_corte = data.get('codigo_corte', '').strip()

        if not archivo or not grupos:
            return jsonify({
                'success': False,
                'message': 'Faltan datos requeridos (archivo, grupos)'
            }), 400

        html = _html_plancha(archivo, grupos, codigo_corte)

        return jsonify({
            'success': True,
            'html': html,
            'total_etiquetas': len(grupos)
        })
        
    except Exception as e:
        return error_interno(e, 'Error al generar HTML')


_COLOR_PALETA = ['#d97706','#2563eb','#059669','#7c3aed','#dc2626','#0891b2',
                 '#db2777','#65a30d','#0d9488','#ea580c','#4f46e5','#be185d']

def _get_cable_color(cod_cable, color_map=None):
    if not cod_cable or str(cod_cable).strip() == '' or str(cod_cable).lower() == 'nan':
        return '#6b7280'
    key = str(cod_cable).strip().upper()
    if color_map and key in color_map:
        return color_map[key]
    h = 0
    for c in key:
        h = (h * 31 + ord(c)) & 0xFFFFFFFF
    return _COLOR_PALETA[h % len(_COLOR_PALETA)]


def generar_html_etiquetas_impresion(grupos, archivo, codigo_corte="", color_map=None, text_color_map=None):
    """
    Generar HTML con CSS para imprimir etiquetas en impresora normal
    Formato: 13 columnas x 5 filas = 65 etiquetas por hoja A4 apaisada
    """
    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Etiquetas - {archivo}</title>
    <style>
        @media print {{
            @page {{
                size: A4 landscape;
                margin: 10mm 10mm 10mm 8mm;
            }}
            body {{
                margin: 0;
                padding: 0;
            }}
            .no-print {{
                display: none;
            }}
            .page-break {{
                page-break-after: always;
                page-break-inside: avoid;
                break-after: page;
            }}
            .etiquetas-container {{
                page-break-inside: avoid;
                break-inside: avoid;
            }}
        }}
        
        body {{
            font-family: Arial, sans-serif;
            padding: 0;
            margin: 0;
            display: flex;
            flex-direction: column;
            align-items: center;
        }}
        
        .header {{
            text-align: center;
            margin-bottom: 10px;
            padding: 10px;
            background: #f0f0f0;
            border-radius: 5px;
        }}
        
        .no-print {{
            margin-bottom: 15px;
            text-align: center;
        }}
        
        .etiquetas-container {{
            display: grid;
            grid-template-columns: repeat(13, 21.3mm);
            grid-template-rows: repeat(5, 38mm);
            gap: 0;
            width: fit-content;
            margin: 0 auto;
            justify-content: center;
        }}
        
        .etiqueta {{
            width: 21.3mm;
            height: 38mm;
            border: 2px solid #333;
            padding: 0;
            background: white;
            box-sizing: border-box;
            overflow: hidden;
            display: flex;
            flex-direction: column;
            break-inside: avoid;
            page-break-inside: avoid;
            -webkit-print-color-adjust: exact;
            print-color-adjust: exact;
            color-adjust: exact;
        }}
        
        .etiqueta-top {{
            height: 19mm;
            display: flex;
            flex-direction: column;
            justify-content: center;
            align-items: center;
            background: linear-gradient(135deg, #f0f9ff 0%, #e0f2fe 100%);
            border-bottom: 2px solid #0ea5e9;
            padding: 2mm 1mm;
            gap: 1mm;
            -webkit-print-color-adjust: exact;
            print-color-adjust: exact;
            color-adjust: exact;
        }}
        
        .etiqueta-numero {{
            font-size: 16pt;
            font-weight: bold;
            padding: 2mm 4mm;
            border-radius: 4mm;
            min-width: 10mm;
            text-align: center;
            white-space: nowrap;
            box-shadow: 0 2px 4px rgba(0,0,0,0.2);
            -webkit-print-color-adjust: exact;
            print-color-adjust: exact;
            color-adjust: exact;
        }}
        
        .etiqueta-elemento {{
            font-size: 9pt;
            font-weight: bold;
            color: #1e40af;
            text-align: center;
            line-height: 1.1;
            max-width: 100%;
            overflow: hidden;
            text-overflow: ellipsis;
            display: -webkit-box;
            -webkit-line-clamp: 2;
            -webkit-box-orient: vertical;
            word-break: break-word;
        }}
        
        .etiqueta-bottom {{
            height: 19mm;
            display: flex;
            flex-direction: column;
            justify-content: center;
            align-items: center;
            background: white;
            padding: 2mm 1mm;
            gap: 0.5mm;
        }}
        
        .etiqueta-info-line {{
            font-size: 7pt;
            text-align: center;
            line-height: 1.2;
            width: 100%;
        }}
        
        .etiqueta-corte {{
            font-weight: bold;
            color: #059669;
            font-size: 7pt;
            background: #d1fae5;
            padding: 0.5mm 2mm;
            border-radius: 2mm;
            margin-bottom: 0.5mm;
        }}
        
        .etiqueta-cable {{
            font-weight: bold;
            color: #2563eb;
            font-size: 8pt;
        }}
        
        .etiqueta-descripcion {{
            color: #334155;
            font-size: 7pt;
        }}
        
        .etiqueta-seccion {{
            color: #64748b;
            font-size: 7pt;
            background: #f1f5f9;
            padding: 0.5mm 2mm;
            border-radius: 2mm;
            margin-top: 0.5mm;
        }}
        
        /* Reserva: etiquetas que la máquina junta con otra y no se usan en el corte */
        .etiqueta-vacia {{
            visibility: hidden;
        }}

        .etiqueta-reserva {{
            border-style: dashed !important;
            position: relative;
        }}

        .etiqueta-reserva::before {{
            content: "RESERVA";
            position: absolute;
            top: 0;
            left: 0;
            right: 0;
            text-align: center;
            background: #dc2626;
            color: #fff;
            font-size: 5.5pt;
            font-weight: bold;
            line-height: 3mm;
            letter-spacing: 0.3pt;
            -webkit-print-color-adjust: exact;
            print-color-adjust: exact;
        }}

        .etiqueta-reserva .etiqueta-bottom {{
            padding: 1mm;
            gap: 0.2mm;
        }}

        .etiqueta-en-paquete {{
            color: #dc2626;
            font-weight: bold;
            font-size: 6pt;
        }}

        /* Estilos para vista previa en pantalla */
        @media screen {{
            .etiquetas-container {{
                transform: scale(1.5);
                transform-origin: top left;
                margin-bottom: 50px;
            }}
        }}
    </style>
</head>
<body>
    <div class="no-print">
        <button onclick="window.print()" style="padding: 10px 20px; font-size: 16px; cursor: pointer; background: #4CAF50; color: white; border: none; border-radius: 5px;">
            🖨️ Imprimir Etiquetas
        </button>
        <button onclick="window.close()" style="padding: 10px 20px; font-size: 16px; cursor: pointer; background: #f44336; color: white; border: none; border-radius: 5px; margin-left: 10px;">
            ✕ Cerrar
        </button>
        <p style="margin-top: 10px; color: #666;">Formato: A4 Apaisado | 13 columnas × 5 filas | 21mm × 38mm por etiqueta</p>
    </div>
    
    <div class="header no-print">
        <h2>Etiquetas de Grupos - {archivo}</h2>
        <p style="margin-top: 10px; color: #666;">Total de etiquetas: {{total}}</p>
    </div>
    
    <div class="etiquetas-container">
"""
    
    def _celda(grupo, i, principal=None):
        """HTML de una etiqueta. 'principal' (texto) marca una etiqueta de reserva."""
        sub_num = grupo.get('sub_numero', 0)
        if sub_num and sub_num > 0:
            numero = f"{grupo.get('numero_etiqueta', i + 1)}.{str(sub_num).zfill(2)}"
        else:
            numero = grupo.get('numero_etiqueta', i + 1)

        es_padre = grupo.get('es_grupo_padre', 0) == 1
        badge_label = f"★ {numero}" if es_padre else str(numero)
        etq_color   = _get_cable_color(grupo.get('cod_cable', ''), color_map=color_map)
        # Color de texto: manual si existe, sino auto por luminancia
        cod_key = str(grupo.get('cod_cable', '')).strip().upper()
        etq_txt_color = (text_color_map or {}).get(cod_key) or _text_color_for_bg(etq_color)
        border_color = '#f59e0b' if es_padre else '#333'
        top_border   = '#f59e0b' if es_padre else '#0ea5e9'
        if principal:
            border_color = '#dc2626'

        # Truncar textos para que quepan en etiquetas pequeñas
        elemento = grupo['elemento'][:15] if len(grupo['elemento']) > 15 else grupo['elemento']
        cod_cable = grupo['cod_cable'][:12] if len(grupo['cod_cable']) > 12 else grupo['cod_cable']
        seccion = grupo.get('seccion', '')[:10] if grupo.get('seccion') else ''

        h = f"""
        <div class="etiqueta{' etiqueta-reserva' if principal else ''}" style="border-color: {border_color};">
            <div class="etiqueta-top" style="border-bottom-color: {top_border};">
                <div class="etiqueta-numero" style="background: {etq_color}; color: {etq_txt_color};">{badge_label}</div>
                <div class="etiqueta-elemento">{elemento}</div>
            </div>
            <div class="etiqueta-bottom">"""

        # Añadir código de corte si existe
        if codigo_corte:
            h += f"""
                <div class="etiqueta-info-line etiqueta-corte">{codigo_corte}</div>"""

        h += f"""
                <div class="etiqueta-info-line etiqueta-cable">{cod_cable}</div>"""

        if seccion:
            h += f"""
                <div class="etiqueta-info-line etiqueta-seccion">{seccion}</div>"""

        if principal:
            h += f"""
                <div class="etiqueta-info-line etiqueta-en-paquete">cortado en {principal}</div>"""

        h += """
            </div>
        </div>
"""
        return h

    # Series en mazo: sus cables no llevan pegatina propia (se juntan bajo la
    # de la serie en el reetiquetado). Si la serie mezcla secciones, una
    # pegatina por sección, no una por cable.
    impresas = []
    secciones_vistas = set()
    for g in grupos:
        if not va_en_mazo(g):
            impresas.append(g)
            continue
        sub = sub_impreso(g)
        clave = (g.get('archivo') or g.get('archivo_excel'), g.get('numero_etiqueta'), sub)
        if sub <= 0 or clave in secciones_vistas:
            continue
        secciones_vistas.add(clave)
        impresas.append({'numero_etiqueta': g.get('numero_etiqueta'), 'sub_numero': sub,
                         'es_grupo_padre': 0, 'cod_cable': '',
                         'elemento': str(g.get('grupo_serie') or ''),
                         'seccion': g.get('seccion') or ''})
    grupos = impresas

    # La máquina de corte junta lo que comparte (cable, elemento), sea cual
    # sea la serie: una etiqueta se queda en la hoja y las demás van a reserva.
    reservas = []   # (grupo, texto de la etiqueta principal)
    ids_reserva = set()
    for c in detectar_colisiones(grupos):
        txt = etiqueta_texto(c['principal'].get('numero_etiqueta'), c['principal'].get('sub_numero'))
        for r in c['reservas']:
            reservas.append((r, txt))
            ids_reserva.add(id(r))
    reservas.sort(key=lambda x: (x[0].get('numero_etiqueta') or 0, x[0].get('sub_numero') or 0))
    normales = [g for g in grupos if id(g) not in ids_reserva]

    # Una sola rejilla 13x5 sobre la hoja troquelada: las etiquetas normales
    # primero y las de reserva a partir de una fila nueva, así cada una cae
    # justo sobre su pegatina y la reserva se despega aparte del corte.
    # (Nada de recuadros con borde o relleno: desplazarían la rejilla.)
    celdas = [_celda(g, i) for i, g in enumerate(normales)]
    if reservas:
        celdas += ['<div class="etiqueta-vacia"></div>'] * (-len(celdas) % 13)
        celdas += [_celda(g, i, principal=txt) for i, (g, txt) in enumerate(reservas)]

    html = html.replace('{total}', str(len(celdas) - celdas.count('<div class="etiqueta-vacia"></div>')), 1)
    for i, celda in enumerate(celdas):
        html += celda
        # Salto de página cada 65 etiquetas (13 columnas x 5 filas)
        if (i + 1) % 65 == 0 and (i + 1) < len(celdas):
            html += """
    </div>
    <div class="page-break"></div>
    <div class="etiquetas-container">
"""

    html += """
    </div>
</body>
</html>
"""

    return html


@bp.route('/api/etiquetas/grupos_bono/<nombre_bono>', methods=['GET'])
def api_etiquetas_grupos_bono(nombre_bono):
    """Obtener etiquetas agrupadas de todos los archivos de un bono"""
    try:
        # Obtener órdenes del bono
        bono_repo = BonoRepository(db)
        bono = bono_repo.obtener_bono_por_nombre(nombre_bono)
        
        if not bono:
            return jsonify({
                'success': False,
                'message': f'Bono {nombre_bono} no encontrado'
            })
        
        # Obtener órdenes asociadas
        orden_repo = OrdenRepository(db)
        ordenes = orden_repo.obtener_ordenes_por_bono(bono['id'])
        
        if not ordenes:
            return jsonify({
                'success': True,
                'grupos': [],
                'total': 0,
                'archivos_procesados': 0
            })
        
        # Obtener códigos de corte de las órdenes (también intentar con archivo_excel)
        codigos = [orden['codigo_corte'] for orden in ordenes if orden.get('codigo_corte')]
        archivos = [orden['archivo_excel'] for orden in ordenes if orden.get('archivo_excel')]
        
        if not codigos and not archivos:
            return jsonify({
                'success': True,
                'grupos': [],
                'total': 0,
                'archivos_procesados': 0
            })
        
        # Construir condiciones LIKE para cada código/archivo
        # Las etiquetas pueden tener el codigo_corte completo (ej: 'h0420724_PC_CAB_...')
        # mientras que las órdenes tienen el código corto (ej: 'H0420724')
        # Se busca por: coincidencia exacta OR que empiece por el código corto
        import sqlite3 as _sqlite3
        
        # Lista de resultados (sin deduplicar por archivo, para que el frontend
        # pueda filtrar por archivo_excel y obtener el número correcto)
        resultados_list = []
        archivos_vistos = set()
        
        with db.engine.connect() as conn:
            raw_conn = conn.connection
            cur = raw_conn.cursor()
            
            # Intentar primero con archivo_excel exacto
            for archivo in archivos:
                nombre_sin_ext = archivo.rsplit('.', 1)[0] if '.' in archivo else archivo
                cur.execute("""
                    SELECT numero_etiqueta, cod_cable, elemento, descripcion, seccion,
                           longitud, de_terminal, num_cables, num_terminales, archivo_excel, codigo_corte,
                           grupo_serie, es_grupo_padre, sub_numero, COALESCE(es_padre_manual, 0), sub_etiqueta
                    FROM etiquetas_elementos
                    WHERE LOWER(archivo_excel) = LOWER(?) OR LOWER(codigo_corte) = LOWER(?)
                    ORDER BY numero_etiqueta, sub_numero
                """, (archivo, nombre_sin_ext))
                rows = cur.fetchall()
                for row in rows:
                    resultados_list.append(row)
                if rows:
                    archivos_vistos.add(archivo)
            
            # Si no hay resultados, buscar por prefijo (código corto al inicio del código largo)
            if not resultados_list:
                for codigo in codigos:
                    cur.execute("""
                        SELECT numero_etiqueta, cod_cable, elemento, descripcion, seccion,
                               longitud, de_terminal, num_cables, num_terminales, archivo_excel, codigo_corte,
                               grupo_serie, es_grupo_padre, sub_numero, COALESCE(es_padre_manual, 0), sub_etiqueta
                        FROM etiquetas_elementos
                        WHERE LOWER(codigo_corte) LIKE LOWER(?) || '%'
                           OR LOWER(codigo_corte) = LOWER(?)
                        ORDER BY numero_etiqueta, sub_numero
                    """, (codigo, codigo))
                    for row in cur.fetchall():
                        resultados_list.append(row)
        
        # Ordenar: primero por archivo (para agrupar), luego por numero_etiqueta
        resultados = sorted(resultados_list, key=lambda r: (r[9] or '', r[0] if r[0] else 0))
        
        grupos = []
        for row in resultados:
            grupos.append({
                'numero_etiqueta': row[0],
                'cod_cable': row[1],
                'elemento': row[2],
                'descripcion': row[3],
                'seccion': row[4],
                'longitud': row[5],
                'de_terminal': row[6],
                'num_cables': row[7],
                'num_terminales': row[8],
                'archivo': row[9],
                'codigo_corte': row[10],
                'grupo_serie': row[11],
                'es_grupo_padre': row[12],
                'sub_numero': row[13],
                'es_padre_manual': row[14],
                'sub_etiqueta': row[15],
            })
        
        return jsonify({
            'success': True,
            'grupos': grupos,
            'total': len(grupos),
            'archivos_procesados': len(set(g['codigo_corte'] for g in grupos if g.get('codigo_corte')))
        })
        
    except Exception as e:
        # El JS comprueba response.ok antes de leer el JSON; un 500 lo
        # trataría como fallo de red, por eso se mantiene el código 200.
        return error_interno(e, 'Error al cargar etiquetas del bono', status=200)


def _series_activas(archivo: str) -> bool:
    with db.engine.connect() as conn:
        fila = conn.execute(text(
            "SELECT series_activas FROM agrupacion_series_config WHERE archivo_excel = :archivo"
        ), {'archivo': archivo}).fetchone()
    return True if fila is None else bool(fila[0])


@bp.route('/api/etiquetas/configuracion_series', methods=['GET', 'POST'])
def api_etiquetas_configuracion_series():
    """Consultar o guardar si se agrupan series en un archivo Excel."""
    try:
        data = request.get_json(silent=True) or {}
        archivo = (request.args.get('archivo') if request.method == 'GET'
                   else data.get('archivo', '')).strip()
        if not archivo:
            return jsonify({'success': False, 'message': 'Falta nombre de archivo'}), 400

        excel_path = _ruta_upload_segura(archivo)
        if not excel_path or not os.path.isfile(excel_path):
            return jsonify({'success': False, 'message': 'Archivo no encontrado'}), 404

        if request.method == 'GET':
            return jsonify({'success': True, 'agrupar_series': _series_activas(archivo)})

        agrupar_series = data.get('agrupar_series')
        if not isinstance(agrupar_series, bool):
            return jsonify({'success': False, 'message': 'Indica si se agrupan las series'}), 400

        anterior = _series_activas(archivo)
        with db.engine.begin() as conn:
            conn.execute(text(
                "DELETE FROM agrupacion_series_config WHERE archivo_excel = :archivo"
            ), {'archivo': archivo})
            conn.execute(text(
                "INSERT INTO agrupacion_series_config (archivo_excel, series_activas) "
                "VALUES (:archivo, :activas)"
            ), {'archivo': archivo, 'activas': int(agrupar_series)})

        try:
            total = _regenerar_etiquetas_archivo(archivo, excel_path)
        except Exception:
            with db.engine.begin() as conn:
                conn.execute(text(
                    "UPDATE agrupacion_series_config SET series_activas = :activas "
                    "WHERE archivo_excel = :archivo"
                ), {'archivo': archivo, 'activas': int(anterior)})
            raise

        return jsonify({
            'success': True,
            'agrupar_series': agrupar_series,
            'total_etiquetas': total,
        })
    except ValueError as e:
        return jsonify({'success': False, 'message': str(e)}), 400
    except Exception as e:
        return error_interno(e, 'Error al guardar la configuración de series')


@bp.route('/api/etiquetas/regenerar', methods=['POST'])
@requiere_pin_admin
def api_etiquetas_regenerar():
    """
    Elimina las etiquetas almacenadas para un archivo y las regenera desde el Excel actual.
    Body JSON: { "archivo": "nombre_del_archivo.xlsx" }
    """
    try:
        data = request.get_json() or {}
        archivo = (data.get('archivo') or '').strip()
        if not archivo:
            return jsonify({'success': False, 'message': 'Falta nombre de archivo'}), 400

        excel_path = _ruta_upload_segura(archivo)
        if not excel_path:
            return jsonify({'success': False, 'message': 'Nombre de archivo no válido'}), 400
        total = _regenerar_etiquetas_archivo(archivo, excel_path)
        return jsonify({'success': True, 'total': total, 'archivo': archivo})

    except FileNotFoundError as e:
        return jsonify({'success': False, 'message': str(e)}), 404
    except UnicodeError as e:
        # UnicodeEncodeError hereda de ValueError, asi que sin esta rama se
        # colaba por la de abajo y el navegador recibia tal cual "'charmap'
        # codec can't encode characters in position 0-1", que no le dice nada
        # a nadie. Es un fallo del servidor: al log con su referencia.
        return error_interno(e, 'Error al regenerar')
    except ValueError as e:
        # Aqui solo deben llegar los motivos que se explican solos (p.ej.
        # faltan columnas en el Excel), porque este texto se le enseña tal
        # cual al que pulsa el boton.
        return jsonify({'success': False, 'message': str(e)}), 400
    except Exception as e:
        return error_interno(e, 'Error al regenerar')


def _regenerar_etiquetas_archivo(archivo: str, excel_path: str) -> int:
    """
    Sustituye las etiquetas de 'archivo' por las que salgan del Excel actual.
    Devuelve el número de etiquetas generadas.

    Si algo falla, las etiquetas anteriores siguen intactas.
    """
    return regenerar_etiquetas_con_resumen(archivo, excel_path)['total']


def _clave_etiqueta(cod_cable, elemento, grupo_serie=None):
    return (str(cod_cable or '').strip(), str(elemento or '').strip(),
            str(grupo_serie or '').strip())


def _terminales(texto):
    return {t.strip().upper() for t in (texto or '').split(',') if t.strip()}


def _foto_etiquetas(conn, archivo):
    """Etiquetas guardadas de 'archivo' por clave, y sus reagrupaciones manuales.

    Las reagrupaciones se describen por clave (cable, elemento), no por número:
    el número es lo que cambia al regenerar, la clave es lo que sobrevive.
    """
    filas = conn.execute(text(
        "SELECT numero_etiqueta, sub_numero, es_grupo_padre, COALESCE(es_padre_manual, 0), "
        "grupo_serie, cod_cable, elemento, descripcion, seccion, longitud, de_terminal, "
        "num_cables FROM etiquetas_elementos WHERE archivo_excel = :a "
        "ORDER BY numero_etiqueta, sub_numero"
    ), {'a': archivo}).fetchall()
    por_clave = {}
    manuales = {}
    padres_manuales = {f[0] for f in filas if f[1] == 0 and f[3] == 1}
    for f in filas:
        numero, sub, _, _, serie, cable, elemento = f[:7]
        clave = _clave_etiqueta(cable, elemento, serie)
        por_clave[clave] = {
            'numero': numero, 'sub': sub, 'descripcion': f[7], 'seccion': f[8],
            'longitud': f[9], 'de_terminal': f[10], 'num_cables': f[11],
        }
        if numero in padres_manuales:
            grupo = manuales.setdefault(numero, {'padre': None, 'hijos': []})
            if sub == 0:
                grupo['padre'] = clave
            else:
                grupo['hijos'].append(clave)
    return por_clave, [g for _, g in sorted(manuales.items()) if g['padre'] and g['hijos']]


def _aplicar_reagrupaciones(generadas, manuales):
    """Rehace sobre las etiquetas recién calculadas las reagrupaciones manuales.

    Solo si el padre y todos sus hijos siguen siendo etiquetas sueltas y
    comparten terminal (lo mismo que exige reagrupar a mano). Si no, ese grupo
    no se hereda y se cuenta, para que alguien lo revise: medio grupo sería
    peor que ninguno. Al final numera sin huecos, como _compactar_numeracion.
    """
    sueltas = {
        _clave_etiqueta(g['cod_cable'], g['elemento']): g for g in generadas
        if g['sub_numero'] == 0 and not g['es_grupo_padre'] and not g['grupo_serie']
    }
    heredadas, no_heredadas = 0, []
    for grupo in manuales:
        padre = sueltas.get(grupo['padre'])
        hijos = [sueltas.get(clave) for clave in grupo['hijos']]
        valido = padre is not None and all(h is not None for h in hijos)
        if valido:
            t_padre = _terminales(padre['de_terminal'])
            for hijo in hijos:
                t_hijo = _terminales(hijo['de_terminal'])
                if t_padre and t_hijo and not (t_padre & t_hijo):
                    valido = False
        if not valido:
            no_heredadas.append(f'{grupo["padre"][0]} {grupo["padre"][1]}')
            continue
        padre['es_grupo_padre'] = 1
        padre['es_padre_manual'] = 1
        for sub, (clave, hijo) in enumerate(zip(grupo['hijos'], hijos), 1):
            hijo['numero_etiqueta_original'] = hijo['numero_etiqueta']
            hijo['numero_etiqueta'] = padre['numero_etiqueta']
            hijo['sub_numero'] = sub
            sueltas.pop(clave, None)
        sueltas.pop(grupo['padre'], None)
        heredadas += 1

    nuevos = {viejo: nuevo for nuevo, viejo in enumerate(
        sorted({g['numero_etiqueta'] for g in generadas}), 1)}
    for g in generadas:
        g['numero_etiqueta'] = nuevos[g['numero_etiqueta']]
    return heredadas, no_heredadas


def _comparar_etiquetas(anteriores, generadas):
    """Qué cambia respecto a las etiquetas que había, por clave."""
    nuevas_por_clave = {
        _clave_etiqueta(g['cod_cable'], g['elemento'], g['grupo_serie']): g
        for g in generadas if g['cod_cable'] != 'GRUPO_SERIE'
    }
    anteriores = {c: v for c, v in anteriores.items() if c[0] != 'GRUPO_SERIE'}

    cambios = {'datos': [], 'nuevas': [], 'quitadas': [], 'renumeradas': []}
    for clave, g in nuevas_por_clave.items():
        nombre = f'{clave[0]} {clave[1]}'
        antes = anteriores.get(clave)
        if antes is None:
            cambios['nuevas'].append(nombre)
            continue
        if (antes['numero'], antes['sub']) != (g['numero_etiqueta'], g['sub_numero']):
            cambios['renumeradas'].append(nombre)
        distintos = []
        for campo in ('longitud', 'descripcion', 'seccion', 'de_terminal', 'num_cables'):
            a, b = antes[campo], g[campo]
            if campo == 'longitud':
                iguales = abs(float(a or 0) - float(b or 0)) < 1e-9
            else:
                iguales = str(a if a is not None else '') == str(b if b is not None else '')
            if not iguales:
                distintos.append(campo)
        if distintos:
            cambios['datos'].append(f'{nombre} ({", ".join(distintos)})')
    cambios['quitadas'] = [f'{c[0]} {c[1]}' for c in anteriores if c not in nuevas_por_clave]
    return cambios


def regenerar_etiquetas_con_resumen(archivo: str, excel_path: str, heredar_de: str = None) -> dict:
    """Como _regenerar_etiquetas_archivo, pero conservando lo hecho a mano.

    Compara con las etiquetas de 'heredar_de' (por defecto, las que ya tenía
    'archivo'; en una ED nueva, las de la anterior), rehace sus reagrupaciones
    manuales y devuelve qué ha cambiado:
      {'total', 'reagrupaciones_heredadas', 'reagrupaciones_no_heredadas',
       'cambios': {'datos', 'nuevas', 'quitadas', 'renumeradas'}}
    """
    if not os.path.exists(excel_path):
        raise FileNotFoundError(f'Archivo no encontrado: {archivo}')

    # 1. Leer Excel y calcular las etiquetas nuevas.
    #    Las viejas NO se tocan todavia: si el Excel no se puede leer o le
    #    faltan columnas, el archivo se queda con las etiquetas que ya tenia.
    #    (Antes se borraba aqui y se hacia commit: cualquier fallo posterior
    #    dejaba el archivo sin ninguna etiqueta, y engastado daba el terminal
    #    por completado porque no encontraba paquetes.)
    df = leer_excel_cacheado(excel_path)
    series_activas = _series_activas(archivo)

    if 'Cod. cable' not in df.columns or 'De Elemento Etiquetas' not in df.columns:
        raise ValueError('El archivo no tiene las columnas requeridas (Cod. cable, De Elemento Etiquetas)')

    # Filtrar filas auxiliares (sin Cod. cable o sin Sección) — misma lógica que agrupar_por_cable_elemento
    _sec_col = 'Sección' if 'Sección' in df.columns else ('Seccion' if 'Seccion' in df.columns else None)
    _mask_validas = df['Cod. cable'].notna() & (df['Cod. cable'].astype(str).str.strip() != '')
    if _sec_col:
        _mask_validas &= df[_sec_col].notna() & (df[_sec_col].astype(str).str.strip() != '')
    df = df[_mask_validas].copy()

    grupos_generados = []
    numero_etiqueta = 1
    codigo_corte = archivo.replace('.xlsx', '').replace('.xls', '')

    # Añadir columna con serie limpia para poder agrupar por (cable, elemento, serie)
    def _limpiar_serie(val):
        try:
            if pd.isna(val): return ''
        except Exception:
            pass
        s = str(val).strip()
        if s.endswith('.0'):
            try: s = str(int(float(s)))
            except ValueError: pass
        return '' if s.lower() in ('nan', 'none', '') else s

    df = df.copy()
    df['_sc'] = df['Series'].apply(_limpiar_serie) if 'Series' in df.columns else ''

    # Agrupar por (cable, elemento, serie) — mismo elemento puede estar en varias series
    _gb_keys = ['Cod. cable', 'De Elemento Etiquetas', '_sc']
    agrupados = df.groupby(_gb_keys).first().reset_index()

    series_dict_r = {}
    series_orden_r = []
    individuales_r = {}

    for _, row in agrupados.iterrows():
        cod_cable = str(row['Cod. cable'])
        elemento  = str(row['De Elemento Etiquetas']).strip()
        sc        = str(row['_sc']).strip()
        if sc and series_activas:
            if sc not in series_dict_r:
                series_dict_r[sc] = []
                series_orden_r.append(sc)
            series_dict_r[sc].append((cod_cable, elemento, row))
        else:
            individuales_r.setdefault((cod_cable, elemento), (cod_cable, elemento, row))

    def _get_cols_r(row_data):
        desc = str(row_data.get('Descripción Cable', row_data.get('Descripción', '')))
        sec  = str(row_data.get('Sección', row_data.get('Seccion', '')))
        try:
            lon = float(row_data.get('Longitud', 0) or 0)
        except (ValueError, TypeError):
            lon = 0.0
        det = str(row_data.get('De Terminal', ''))
        return desc, sec, lon, det

    for serie_code in series_orden_r:
        miembros = series_dict_r[serie_code]
        total_cables = total_terminales = 0
        primer_det = primer_desc = primer_sec = ''
        for cod_cable, elemento, row_data in miembros:
            # contar solo filas de esta serie concreta
            mask = ((df['Cod. cable'] == cod_cable) &
                    (df['De Elemento Etiquetas'] == elemento) &
                    (df['_sc'] == serie_code))
            nc = int(mask.sum())
            total_cables += nc
            total_terminales += nc
            desc, sec, _, det = _get_cols_r(row_data)
            if not primer_det:  primer_det  = det
            if not primer_desc: primer_desc = desc
            if not primer_sec:  primer_sec  = sec

        grupos_generados.append({
            'numero_etiqueta': numero_etiqueta, 'sub_numero': 0, 'es_grupo_padre': 1,
            'grupo_serie': serie_code, 'cod_cable': 'GRUPO_SERIE', 'elemento': serie_code,
            'descripcion': f'Grupo serie {serie_code}', 'seccion': primer_sec,
            'longitud': 0.0, 'de_terminal': primer_det, 'num_cables': total_cables,
            'num_terminales': total_terminales, 'archivo': archivo, 'codigo_corte': codigo_corte
        })
        # La serie va en mazo: sus cables no llevan etiqueta propia, se juntan
        # bajo la de la serie. Solo si mezcla secciones, una sub-etiqueta por
        # sección (ver app/colisiones_etiquetas.py).
        secciones = []
        for _, _, row_data in miembros:
            sec = _get_cols_r(row_data)[1]
            if sec not in secciones:
                secciones.append(sec)
        for sub_idx, (cod_cable, elemento, row_data) in enumerate(miembros, 1):
            mask = ((df['Cod. cable'] == cod_cable) &
                    (df['De Elemento Etiquetas'] == elemento) &
                    (df['_sc'] == serie_code))
            nc = int(mask.sum())
            desc, sec, lon, det = _get_cols_r(row_data)
            grupos_generados.append({
                'numero_etiqueta': numero_etiqueta, 'sub_numero': sub_idx, 'es_grupo_padre': 0,
                'sub_etiqueta': secciones.index(sec) + 1 if len(secciones) > 1 else 0,
                'grupo_serie': serie_code, 'cod_cable': cod_cable, 'elemento': elemento,
                'descripcion': desc, 'seccion': sec, 'longitud': lon, 'de_terminal': det,
                'num_cables': nc, 'num_terminales': nc, 'archivo': archivo, 'codigo_corte': codigo_corte
            })
        numero_etiqueta += 1

    for cod_cable, elemento, row_data in individuales_r.values():
        mask = ((df['Cod. cable'].astype(str) == cod_cable) &
                (df['De Elemento Etiquetas'].astype(str).str.strip() == elemento))
        if series_activas:
            mask &= df['_sc'] == ''
        nc = int(mask.sum())
        desc, sec, lon, det = _get_cols_r(row_data)
        grupos_generados.append({
            'numero_etiqueta': numero_etiqueta, 'sub_numero': 0, 'es_grupo_padre': 0,
            'grupo_serie': None, 'cod_cable': cod_cable, 'elemento': elemento,
            'descripcion': desc, 'seccion': sec, 'longitud': lon, 'de_terminal': det,
            'num_cables': nc, 'num_terminales': nc, 'archivo': archivo, 'codigo_corte': codigo_corte
        })
        numero_etiqueta += 1

    # 2. Sustituir: borrado e insercion en la MISMA transaccion. O queda el
    #    juego nuevo entero, o se queda el viejo; nunca la tabla a medias.
    #    Lo hecho a mano se lee dentro de la misma transaccion, antes de borrar.
    query_ins = """
        INSERT INTO etiquetas_elementos
        (archivo_excel, codigo_corte, numero_etiqueta, sub_numero, es_grupo_padre,
         grupo_serie, cod_cable, elemento, descripcion, seccion, longitud,
         de_terminal, num_cables, num_terminales, numero_etiqueta_original, es_padre_manual,
         sub_etiqueta)
        VALUES (:archivo, :codigo_corte, :numero, :sub_numero, :es_grupo_padre,
                :grupo_serie, :cod_cable, :elemento, :descripcion, :seccion, :longitud,
                :de_terminal, :num_cables, :num_terminales, :original, :manual,
                :sub_etiqueta)
    """
    with db.engine.connect() as conn:
        anteriores, manuales = _foto_etiquetas(conn, heredar_de or archivo)
        heredadas, no_heredadas = _aplicar_reagrupaciones(grupos_generados, manuales)
        cambios = _comparar_etiquetas(anteriores, grupos_generados) if anteriores else None
        conn.execute(
            text("DELETE FROM etiquetas_elementos WHERE archivo_excel = :a"), {'a': archivo}
        )
        for g in grupos_generados:
            conn.execute(text(query_ins), {
                'archivo': g['archivo'], 'codigo_corte': g['codigo_corte'],
                'numero': g['numero_etiqueta'], 'sub_numero': g['sub_numero'],
                'es_grupo_padre': g['es_grupo_padre'], 'grupo_serie': g['grupo_serie'],
                'cod_cable': g['cod_cable'], 'elemento': g['elemento'],
                'descripcion': g['descripcion'], 'seccion': g['seccion'],
                'longitud': g['longitud'], 'de_terminal': g['de_terminal'],
                'num_cables': g['num_cables'], 'num_terminales': g['num_terminales'],
                'original': g.get('numero_etiqueta_original'),
                'manual': g.get('es_padre_manual', 0),
                'sub_etiqueta': g.get('sub_etiqueta'),
            })
        conn.commit()

    print(f"{len(grupos_generados)} etiquetas regeneradas para {archivo} "
          f"({heredadas} reagrupaciones manuales heredadas, {len(no_heredadas)} no)")
    return {
        'total': len(grupos_generados),
        'reagrupaciones_heredadas': heredadas,
        'reagrupaciones_no_heredadas': no_heredadas,
        'cambios': cambios,
    }


def texto_resumen_etiquetas(resumen):
    """Una frase para el mensaje de la subida; '' si no hay nada que contar."""
    if not resumen:
        return ''
    partes = []
    if resumen['reagrupaciones_heredadas']:
        partes.append(f"{resumen['reagrupaciones_heredadas']} reagrupaciones manuales conservadas")
    if resumen['reagrupaciones_no_heredadas']:
        partes.append(f"{len(resumen['reagrupaciones_no_heredadas'])} reagrupaciones NO conservadas "
                      f"({', '.join(resumen['reagrupaciones_no_heredadas'])}): rehazlas en Etiquetas")
    cambios = resumen.get('cambios')
    if cambios:
        if cambios['datos']:
            partes.append(f"{len(cambios['datos'])} etiquetas con datos cambiados")
        if cambios['nuevas']:
            partes.append(f"{len(cambios['nuevas'])} nuevas")
        if cambios['quitadas']:
            partes.append(f"{len(cambios['quitadas'])} quitadas")
        if cambios['renumeradas']:
            partes.append(f"{len(cambios['renumeradas'])} cambian de número: "
                          "reimprime sus etiquetas")
        elif not (cambios['nuevas'] or cambios['quitadas']):
            partes.append('mismos números de etiqueta que antes')
    return ('Etiquetas: ' + '; '.join(partes) + '.') if partes else ''


@bp.route('/api/etiquetas/buscar_por_numero', methods=['POST'])
def api_etiquetas_buscar_por_numero():
    """Buscar grupo por número de etiqueta"""
    try:
        data = request.get_json()
        numero_etiqueta = data.get('numero_etiqueta')
        
        if not numero_etiqueta:
            return jsonify({
                'success': False,
                'message': 'Número de etiqueta requerido'
            })
        
        # Buscar en base de datos
        query = """
            SELECT 
                numero_etiqueta,
                cod_cable,
                elemento,
                descripcion,
                seccion,
                longitud,
                de_terminal,
                num_cables,
                num_terminales
            FROM etiquetas_elementos
            WHERE numero_etiqueta = :numero
            LIMIT 1
        """
        
        with db.engine.connect() as conn:
            resultado = conn.execute(text(query), {'numero': numero_etiqueta}).fetchone()
        
        if not resultado:
            return jsonify({
                'success': False,
                'message': f'No se encontró etiqueta #{numero_etiqueta}'
            })
        
        grupo = {
            'numero_etiqueta': resultado[0],
            'cod_cable': resultado[1],
            'elemento': resultado[2],
            'descripcion': resultado[3],
            'seccion': resultado[4],
            'longitud': resultado[5],
            'de_terminal': resultado[6],
            'num_cables': resultado[7],
            'num_terminales': resultado[8]
        }
        
        return jsonify({
            'success': True,
            'grupo': grupo
        })
        
    except Exception as e:
        return error_interno(e, 'Error al buscar etiqueta')


# ==================== REAGRUPACIÓN MANUAL ====================

def _compactar_numeracion(archivo: str, conn) -> dict:
    """Renumera los grupos de un archivo sin huecos. Devuelve mapa {viejo: nuevo}."""
    filas = conn.execute(text(
        "SELECT DISTINCT numero_etiqueta FROM etiquetas_elementos "
        "WHERE archivo_excel = :a AND sub_numero = 0 ORDER BY numero_etiqueta"
    ), {'a': archivo}).fetchall()
    numeros = [r[0] for r in filas]
    mapa = {}
    for nuevo_num, viejo_num in enumerate(numeros, 1):
        if nuevo_num != viejo_num:
            mapa[viejo_num] = nuevo_num
    # Procesar de menor a mayor: los movimientos siempre van hacia abajo (sin conflictos)
    for viejo, nuevo in sorted(mapa.items()):
        conn.execute(text(
            "UPDATE etiquetas_elementos SET numero_etiqueta = :nuevo "
            "WHERE archivo_excel = :a AND numero_etiqueta = :viejo"
        ), {'nuevo': nuevo, 'a': archivo, 'viejo': viejo})
    return mapa


@bp.route('/api/etiquetas/candidatos_reagrupar', methods=['GET'])
def api_etiquetas_candidatos_reagrupar():
    """Etiquetas del mismo archivo/cable con terminal solapado, válidas como hijos del padre dado."""
    try:
        archivo = request.args.get('archivo', '').strip()
        numero_padre = request.args.get('numero_padre', type=int)
        if not archivo or numero_padre is None:
            return jsonify({'success': False, 'message': 'Faltan parámetros'}), 400

        with db.engine.connect() as conn:
            padre = conn.execute(text(
                "SELECT cod_cable, de_terminal FROM etiquetas_elementos "
                "WHERE archivo_excel = :a AND numero_etiqueta = :n AND sub_numero = 0"
            ), {'a': archivo, 'n': numero_padre}).fetchone()
            if not padre:
                return jsonify({'success': False, 'message': 'Etiqueta padre no encontrada'}), 404

            padre_cable = padre[0]
            padre_terminales = {t.strip().upper() for t in (padre[1] or '').split(',') if t.strip()}

            rows = conn.execute(text("""
                SELECT numero_etiqueta, cod_cable, elemento, de_terminal, descripcion, seccion
                FROM etiquetas_elementos
                WHERE archivo_excel = :a
                  AND cod_cable = :cable
                  AND sub_numero = 0
                  AND numero_etiqueta != :padre
                  AND COALESCE(es_padre_manual, 0) = 0
                  AND es_grupo_padre = 0
                ORDER BY numero_etiqueta
            """), {'a': archivo, 'cable': padre_cable, 'padre': numero_padre}).fetchall()

        candidatos = []
        for r in rows:
            terminales_cand = {t.strip().upper() for t in (r[3] or '').split(',') if t.strip()}
            compatible = bool(padre_terminales & terminales_cand) if (padre_terminales and terminales_cand) else True
            candidatos.append({
                'numero_etiqueta': r[0],
                'cod_cable': r[1],
                'elemento': r[2],
                'de_terminal': r[3],
                'descripcion': r[4],
                'seccion': r[5],
                'compatible': compatible,
            })
        return jsonify({'success': True, 'candidatos': candidatos})
    except Exception as e:
        return error_interno(e, 'Error al obtener candidatos')


@bp.route('/api/etiquetas/reagrupar_manual', methods=['POST'])
def api_etiquetas_reagrupar_manual():
    """Fusiona hijos bajo el padre: reasigna numero_etiqueta/sub_numero y compacta el archivo."""
    try:
        data = request.get_json() or {}
        archivo = data.get('archivo', '').strip()
        numero_padre = data.get('numero_padre')
        hijos = data.get('hijos', [])

        if not archivo or numero_padre is None or not hijos:
            return jsonify({'success': False, 'message': 'Faltan parámetros (archivo, numero_padre, hijos)'}), 400
        if len(hijos) > 20:
            return jsonify({'success': False, 'message': 'Máximo 20 hijos por grupo'}), 400

        with db.engine.connect() as conn:
            padre_row = conn.execute(text(
                "SELECT cod_cable, de_terminal FROM etiquetas_elementos "
                "WHERE archivo_excel = :a AND numero_etiqueta = :n AND sub_numero = 0"
            ), {'a': archivo, 'n': numero_padre}).fetchone()
            if not padre_row:
                return jsonify({'success': False, 'message': 'Etiqueta padre no encontrada'}), 404

            padre_cable = padre_row[0]
            padre_terminales = {t.strip().upper() for t in (padre_row[1] or '').split(',') if t.strip()}

            for hijo_num in hijos:
                hijo_row = conn.execute(text(
                    "SELECT cod_cable, de_terminal FROM etiquetas_elementos "
                    "WHERE archivo_excel = :a AND numero_etiqueta = :n AND sub_numero = 0"
                ), {'a': archivo, 'n': hijo_num}).fetchone()
                if not hijo_row:
                    return jsonify({'success': False, 'message': f'Hijo {hijo_num} no encontrado o no es independiente'}), 400
                if hijo_row[0] != padre_cable:
                    return jsonify({'success': False, 'message': f'Hijo {hijo_num} tiene cod_cable diferente al padre'}), 400
                terminales_hijo = {t.strip().upper() for t in (hijo_row[1] or '').split(',') if t.strip()}
                if padre_terminales and terminales_hijo and not (padre_terminales & terminales_hijo):
                    return jsonify({'success': False, 'message': f'Hijo {hijo_num} no comparte ningún terminal con el padre'}), 400

            max_sub = conn.execute(text(
                "SELECT COALESCE(MAX(sub_numero), 0) FROM etiquetas_elementos "
                "WHERE archivo_excel = :a AND numero_etiqueta = :n"
            ), {'a': archivo, 'n': numero_padre}).scalar() or 0

            conn.execute(text(
                "UPDATE etiquetas_elementos SET es_grupo_padre = 1, es_padre_manual = 1 "
                "WHERE archivo_excel = :a AND numero_etiqueta = :n AND sub_numero = 0"
            ), {'a': archivo, 'n': numero_padre})

            for sub_idx, hijo_num in enumerate(hijos, max_sub + 1):
                conn.execute(text("""
                    UPDATE etiquetas_elementos
                    SET numero_etiqueta = :padre,
                        sub_numero = :sub,
                        numero_etiqueta_original = :original
                    WHERE archivo_excel = :a AND numero_etiqueta = :hijo AND sub_numero = 0
                """), {'padre': numero_padre, 'sub': sub_idx, 'original': hijo_num,
                       'a': archivo, 'hijo': hijo_num})

            mapa = _compactar_numeracion(archivo, conn)
            conn.commit()

        nuevo_padre = mapa.get(numero_padre, numero_padre)
        return jsonify({'success': True, 'nuevo_numero_padre': nuevo_padre, 'mapa_renumeracion': mapa})
    except Exception as e:
        return error_interno(e, 'Error al reagrupar')


@bp.route('/api/etiquetas/desagrupar', methods=['POST'])
def api_etiquetas_desagrupar():
    """Deshace una reagrupación manual: libera los hijos a slots independientes y compacta."""
    try:
        data = request.get_json() or {}
        archivo = data.get('archivo', '').strip()
        numero_grupo = data.get('numero_grupo')

        if not archivo or numero_grupo is None:
            return jsonify({'success': False, 'message': 'Faltan parámetros'}), 400

        with db.engine.connect() as conn:
            padre_row = conn.execute(text(
                "SELECT es_padre_manual FROM etiquetas_elementos "
                "WHERE archivo_excel = :a AND numero_etiqueta = :n AND sub_numero = 0"
            ), {'a': archivo, 'n': numero_grupo}).fetchone()
            if not padre_row or padre_row[0] != 1:
                return jsonify({'success': False, 'message': 'No es un grupo de reagrupación manual'}), 400

            hijos = conn.execute(text(
                "SELECT sub_numero, COALESCE(numero_etiqueta_original, sub_numero) "
                "FROM etiquetas_elementos "
                "WHERE archivo_excel = :a AND numero_etiqueta = :n AND sub_numero > 0 "
                "ORDER BY sub_numero"
            ), {'a': archivo, 'n': numero_grupo}).fetchall()

            # Mover a números temporales (100000 + original) para evitar conflictos al restaurar
            TEMP = 100000
            for sub, orig in hijos:
                conn.execute(text("""
                    UPDATE etiquetas_elementos
                    SET numero_etiqueta = :tmp, sub_numero = 0, numero_etiqueta_original = NULL
                    WHERE archivo_excel = :a AND numero_etiqueta = :n AND sub_numero = :sub
                """), {'tmp': TEMP + orig, 'a': archivo, 'n': numero_grupo, 'sub': sub})

            # Mover de temporales a originales
            for _, orig in hijos:
                conn.execute(text(
                    "UPDATE etiquetas_elementos SET numero_etiqueta = :orig "
                    "WHERE archivo_excel = :a AND numero_etiqueta = :tmp AND sub_numero = 0"
                ), {'orig': orig, 'a': archivo, 'tmp': TEMP + orig})

            conn.execute(text(
                "UPDATE etiquetas_elementos SET es_grupo_padre = 0, es_padre_manual = 0 "
                "WHERE archivo_excel = :a AND numero_etiqueta = :n AND sub_numero = 0"
            ), {'a': archivo, 'n': numero_grupo})

            mapa = _compactar_numeracion(archivo, conn)
            conn.commit()

        return jsonify({'success': True, 'mapa_renumeracion': mapa})
    except Exception as e:
        return error_interno(e, 'Error al desagrupar')
