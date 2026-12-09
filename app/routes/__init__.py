"""
Rutas de la aplicación, organizadas en módulos por dominio.

Todos los módulos registran sus rutas sobre el blueprint compartido 'main'
(definido en app/routes/base.py), así que las URLs y los url_for('main.x')
de las plantillas no cambian respecto al antiguo routes.py monolítico.
"""
from app.routes.base import bp, set_db


def init_routes(app):
    """Inicializar rutas con la instancia de DB y registrar el blueprint en esta app"""
    # La app del modo demo no se queda con el proxy global: fuera de una
    # petición (hilos), la BD por defecto tiene que seguir siendo la real.
    if not app.config.get('MODO_DEMO'):
        set_db(app.extensions['db'])

    # Importar los módulos registra sus rutas en el blueprint compartido
    from app.routes import (  # noqa: F401
        paginas,
        manguitos,
        mangueras_propuestas,
        engastado_propuestas,
        mangueras_trabajo,
        manguitos_trabajo,
        tiempos_ordenes,
        proyectos,
        ordenes,
        bonos,
        bonos_asistente,
        carros,
        archivos,
        puestos,
        maquinas_rfid,
        calibracion,
        cable_colores,
        operarios,
        reports,
        trabajo_v3,
        sistema,
        etiquetas,
        progreso,
        pick_to_light,
        pantalla_p4,
        ensayos,
        embalaje,
        formacion,
        demo,
        acceso_paw,
    )

    app.register_blueprint(bp)
