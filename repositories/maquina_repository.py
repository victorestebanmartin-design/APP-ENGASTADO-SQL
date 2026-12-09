"""
Repositorio de Máquinas de Producción
"""
from typing import List, Dict, Optional
from .base_repository import BaseRepository


class TerminalYaAsignadoError(Exception):
    """El terminal ya esta en otra maquina activa."""

    def __init__(self, terminal: str, maquina_nombre: str):
        self.terminal = terminal
        self.maquina_nombre = maquina_nombre
        super().__init__(f'El terminal {terminal} ya está asignado a {maquina_nombre}')


class MaquinaRepository(BaseRepository):
    """Repositorio para máquinas de producción"""
    
    def crear_maquina(self, id: str, puesto_id: str, nombre: str,
                      modelo: Optional[str] = None, descripcion: Optional[str] = None,
                      tipo_operacion: str = 'MANUAL',
                      matricula: Optional[str] = None,
                      inspeccion_valida_hasta: Optional[str] = None) -> bool:
        """
        Crear nueva máquina
        
        Args:
            id: ID único de la máquina
            puesto_id: ID del puesto al que pertenece
            nombre: Nombre de la máquina
            modelo: Modelo de la máquina (opcional)
            descripcion: Descripción (opcional)
            tipo_operacion: MANUAL, AUTOMATICA o SEMI-AUTOMATICA
            matricula: Matrícula física de la máquina (opcional)
            inspeccion_valida_hasta: Mes hasta el que vale la inspección, AAAA-MM (opcional)

        Returns:
            True si se creó correctamente
        """
        query = """
            INSERT INTO maquinas (id, puesto_id, nombre, modelo, descripcion, tipo_operacion, matricula,
                                  inspeccion_valida_hasta, activo)
            VALUES (:id, :puesto_id, :nombre, :modelo, :descripcion, :tipo_operacion, :matricula,
                    :inspeccion_valida_hasta, 1)
        """
        params = {
            'id': id,
            'puesto_id': puesto_id,
            'nombre': nombre,
            'modelo': modelo,
            'descripcion': descripcion,
            'tipo_operacion': tipo_operacion or 'MANUAL',
            'matricula': matricula or None,
            'inspeccion_valida_hasta': inspeccion_valida_hasta or None
        }
        try:
            self.execute_insert(query, params)
            return True
        except Exception:
            return False
    
    def obtener_maquina(self, id: str) -> Optional[Dict]:
        """Obtener una máquina por ID con información del puesto"""
        query = """
            SELECT m.*, p.nombre as puesto_nombre
            FROM maquinas m
            LEFT JOIN puestos p ON m.puesto_id = p.id
            WHERE m.id = :id AND m.activo = 1
        """
        resultados = self.execute_select(query, {'id': id})
        return resultados[0] if resultados else None

    def obtener_identificacion(self, id: str) -> Optional[Dict]:
        """Nombre y matrícula de una máquina, aunque ya esté dada de baja."""
        resultados = self.execute_select(
            "SELECT id, nombre, matricula FROM maquinas WHERE id = :id", {'id': id})
        return resultados[0] if resultados else None

    def matricula_ocupada(self, matricula: str, excluir_id: Optional[str] = None) -> Optional[str]:
        """Nombre de la máquina activa que ya lleva esa matrícula, o None."""
        resultados = self.execute_select(
            "SELECT id, nombre FROM maquinas WHERE matricula = :m AND activo = 1", {'m': matricula})
        for fila in resultados:
            if fila['id'] != excluir_id:
                return fila['nombre']
        return None

    def obtener_todas_maquinas(self, solo_activas: bool = True) -> List[Dict]:
        """
        Obtener todas las máquinas con información del puesto
        
        Args:
            solo_activas: Si True, solo retorna máquinas activas
        
        Returns:
            Lista de máquinas con información del puesto
        """
        # calibracion_sustituta: la sustituta del envío abierto (app/calibracion.py)
        sustituta = """
                (SELECT c.sustituta_matricula FROM maquinas_calibracion c
                 WHERE c.envio_id = m.calibracion_envio_id AND c.tipo = 'sustituta'
                 ORDER BY c.fecha DESC, c.rowid DESC LIMIT 1) AS calibracion_sustituta"""
        if solo_activas:
            query = f"""
                SELECT m.*, p.nombre as puesto_nombre, {sustituta}
                FROM maquinas m
                LEFT JOIN puestos p ON m.puesto_id = p.id
                WHERE m.activo = 1
                ORDER BY p.nombre, m.nombre
            """
        else:
            query = """
                SELECT m.*, p.nombre as puesto_nombre
                FROM maquinas m
                LEFT JOIN puestos p ON m.puesto_id = p.id
                ORDER BY p.nombre, m.nombre
            """
        return self.execute_select(query)
    
    def obtener_maquinas_por_puesto(self, puesto_id: str) -> List[Dict]:
        """Obtener todas las máquinas de un puesto específico"""
        query = """
            SELECT * FROM maquinas
            WHERE puesto_id = :puesto_id AND activo = 1
            ORDER BY nombre
        """
        return self.execute_select(query, {'puesto_id': puesto_id})
    
    def actualizar_maquina(self, id: str, nombre: Optional[str] = None,
                          modelo: Optional[str] = None, descripcion: Optional[str] = None,
                          puesto_id: Optional[str] = None,
                          tipo_operacion: Optional[str] = None,
                          pdf_instrucciones: Optional[str] = None,
                          limpiar_pdf: bool = False,
                          lleva_regulacion: Optional[bool] = None,
                          pdf_regulacion: Optional[str] = None,
                          limpiar_pdf_regulacion: bool = False,
                          matricula: Optional[str] = None,
                          inspeccion_valida_hasta: Optional[str] = None) -> bool:
        """Actualizar información de una máquina. matricula='' o
        inspeccion_valida_hasta='' la quitan."""
        updates = []
        params = {'id': id}

        if matricula is not None:
            updates.append("matricula = :matricula")
            params['matricula'] = matricula or None

        if inspeccion_valida_hasta is not None:
            updates.append("inspeccion_valida_hasta = :inspeccion_valida_hasta")
            params['inspeccion_valida_hasta'] = inspeccion_valida_hasta or None


        if puesto_id is not None:
            updates.append("puesto_id = :puesto_id")
            params['puesto_id'] = puesto_id
        
        if nombre is not None:
            updates.append("nombre = :nombre")
            params['nombre'] = nombre
        
        if modelo is not None:
            updates.append("modelo = :modelo")
            params['modelo'] = modelo
        
        if descripcion is not None:
            updates.append("descripcion = :descripcion")
            params['descripcion'] = descripcion

        if tipo_operacion is not None:
            updates.append("tipo_operacion = :tipo_operacion")
            params['tipo_operacion'] = tipo_operacion

        if pdf_instrucciones is not None:
            updates.append("pdf_instrucciones = :pdf_instrucciones")
            params['pdf_instrucciones'] = pdf_instrucciones
        elif limpiar_pdf:
            updates.append("pdf_instrucciones = NULL")

        if lleva_regulacion is not None:
            updates.append("lleva_regulacion = :lleva_regulacion")
            params['lleva_regulacion'] = 1 if lleva_regulacion else 0

        if pdf_regulacion is not None:
            updates.append("pdf_regulacion = :pdf_regulacion")
            params['pdf_regulacion'] = pdf_regulacion
        elif limpiar_pdf_regulacion:
            updates.append("pdf_regulacion = NULL")
        
        if not updates:
            return False
        
        updates.append("updated_at = datetime('now')")
        
        query = f"""
            UPDATE maquinas 
            SET {', '.join(updates)}
            WHERE id = :id
        """
        rows = self.execute_update(query, params)
        return rows > 0
    
    def desactivar_maquina(self, id: str) -> bool:
        """Desactivar una máquina (soft delete)"""
        query = """
            UPDATE maquinas 
            SET activo = 0,
                updated_at = datetime('now')
            WHERE id = :id
        """
        rows = self.execute_update(query, {'id': id})
        if rows > 0:
            # La UI promete "elimina tambien las asignaciones de terminales":
            # si se quedaran, esos terminales parecerian libres pero seguirian
            # atados a una maquina que ya no existe.
            self.execute_delete(
                "DELETE FROM maquinas_terminales WHERE maquina_id = :id", {'id': id})
        return rows > 0

    def eliminar_maquina(self, id: str) -> bool:
        """Eliminar permanentemente una máquina"""
        query = "DELETE FROM maquinas WHERE id = :id"
        rows = self.execute_delete(query, {'id': id})
        return rows > 0
    
    def asignar_terminal(self, maquina_id: str, terminal_codigo: str) -> bool:
        """
        Asignar un terminal a una máquina
        
        Args:
            maquina_id: ID de la máquina
            terminal_codigo: Código del terminal
        
        Returns:
            True si se asignó correctamente
        """
        params = {
            'maquina_id': maquina_id,
            'terminal_codigo': terminal_codigo
        }
        # Regla de negocio: un terminal solo puede estar en UNA maquina activa.
        # Se comprueba aqui (y no solo en el endpoint) para que ningun camino
        # que asigne pueda duplicarlo.
        otra = self.verificar_terminal_asignado(terminal_codigo)
        if otra:
            if otra['maquina_id'] == maquina_id:
                return True   # ya estaba ahi: idempotente
            raise TerminalYaAsignadoError(terminal_codigo, otra['maquina_nombre'])
        try:
            # Limpia asignaciones huerfanas: filas de maquinas desactivadas
            # (borrado suave) o inactivas de este mismo terminal. Sin esto el
            # UNIQUE(maquina_id, terminal_codigo) o la comprobacion previa
            # rechazaban la asignacion por una fila que la UI ni siquiera ve.
            self.execute_delete("""
                DELETE FROM maquinas_terminales
                WHERE terminal_codigo = :terminal_codigo
                  AND (activo = 0
                       OR maquina_id NOT IN (SELECT id FROM maquinas WHERE activo = 1))
            """, {'terminal_codigo': terminal_codigo})
            self.execute_insert("""
                INSERT INTO maquinas_terminales (maquina_id, terminal_codigo, activo)
                VALUES (:maquina_id, :terminal_codigo, 1)
            """, params)
            return True
        except Exception:
            # Puede fallar si ya existe
            return False
    
    def desasignar_terminal(self, terminal_codigo: str) -> bool:
        """Desasignar un terminal de su máquina actual"""
        query = """
            DELETE FROM maquinas_terminales
            WHERE terminal_codigo = :terminal_codigo
        """
        rows = self.execute_delete(query, {'terminal_codigo': terminal_codigo})
        return rows > 0
    
    def obtener_terminales_asignados(self, maquina_id: str) -> List[str]:
        """
        Obtener lista de terminales asignados a una máquina
        
        Args:
            maquina_id: ID de la máquina
        
        Returns:
            Lista de códigos de terminales
        """
        query = """
            SELECT terminal_codigo
            FROM maquinas_terminales
            WHERE maquina_id = :maquina_id AND activo = 1
            ORDER BY terminal_codigo
        """
        resultados = self.execute_select(query, {'maquina_id': maquina_id})
        return [r['terminal_codigo'] for r in resultados]
    
    def verificar_terminal_asignado(self, terminal_codigo: str) -> Optional[Dict]:
        """
        Verificar si un terminal está asignado y a qué máquina
        
        Args:
            terminal_codigo: Código del terminal
        
        Returns:
            Dict con información de asignación, o None si no está asignado
        """
        query = """
            SELECT mt.*, m.nombre as maquina_nombre, m.puesto_id, p.nombre as puesto_nombre
            FROM maquinas_terminales mt
            JOIN maquinas m ON mt.maquina_id = m.id
            LEFT JOIN puestos p ON m.puesto_id = p.id
            WHERE mt.terminal_codigo = :terminal_codigo AND mt.activo = 1
              AND m.activo = 1
        """
        resultados = self.execute_select(query, {'terminal_codigo': terminal_codigo})
        return resultados[0] if resultados else None
