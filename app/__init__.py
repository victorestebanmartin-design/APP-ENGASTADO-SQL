"""
Inicialización de la aplicación Flask con SQLite
"""
from flask import Flask, jsonify
from werkzeug.exceptions import HTTPException
from config import Config
import os
import re
import uuid
import logging
from logging.handlers import RotatingFileHandler
import sqlite3


def _quitar_tope_numero_carros(conn):
    """Quita el CHECK (numero BETWEEN 1 AND 6) de una BD existente.

    SQLite no deja borrar un CHECK: hay que recrear la tabla. Las vistas y
    triggers que nombran carros se quitan y se reponen, porque con ellos el
    RENAME falla al no encontrar la tabla. Con foreign_keys en OFF, el DROP no
    pone a NULL el carro_numero de las órdenes."""
    fila = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='carros'").fetchone()
    tope = r'CHECK\s*\(\s*numero\s+BETWEEN\s+1\s+AND\s+6\s*\)'
    if not fila or not re.search(tope, fila[0], re.IGNORECASE):
        return
    tabla_nueva = re.sub(tope, '', fila[0], flags=re.IGNORECASE)
    tabla_nueva = re.sub(r'^CREATE TABLE\s+"?carros"?', 'CREATE TABLE carros_nueva', tabla_nueva, flags=re.IGNORECASE)
    indices = [sql for (sql,) in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='carros' AND sql IS NOT NULL")]
    dependientes = [(tipo, nombre, sql) for tipo, nombre, sql in conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE type IN ('view', 'trigger')")
        if re.search(r'\bcarros\b', sql, re.IGNORECASE)]
    quitar = ''.join(f'DROP {tipo} "{nombre}";\n' for tipo, nombre, _ in dependientes)
    reponer = ''.join(f'{sql};\n' for sql in indices + [sql for _, _, sql in dependientes])
    conn.executescript(f"""
        PRAGMA foreign_keys=OFF;
        BEGIN;
        {quitar}
        {tabla_nueva};
        INSERT INTO carros_nueva SELECT * FROM carros;
        DROP TABLE carros;
        ALTER TABLE carros_nueva RENAME TO carros;
        {reponer}
        COMMIT;
    """)


def _apply_migrations(db_path):
    """Aplica migraciones necesarias a la BD existente."""
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    for tabla, columna, definicion in (
        ('proyectos', 'orden_id', 'TEXT'),
        ('bonos', 'numeracion_carros', "TEXT NOT NULL DEFAULT 'posicional'"),
    ):
        cur.execute(f'PRAGMA table_info({tabla})')
        if columna not in {fila[1] for fila in cur.fetchall()}:
            cur.execute(f'ALTER TABLE {tabla} ADD COLUMN {columna} {definicion}')

    cur.executescript("""
        CREATE TABLE IF NOT EXISTS mangueras_preparaciones (
            orden_id TEXT PRIMARY KEY REFERENCES ordenes_produccion(id) ON DELETE CASCADE,
            inicio TEXT NOT NULL,
            fin TEXT
        );
        CREATE TABLE IF NOT EXISTS mangueras_tramos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            orden_id TEXT NOT NULL REFERENCES ordenes_produccion(id) ON DELETE CASCADE,
            login_id TEXT NOT NULL,
            operario_id TEXT NOT NULL,
            operario_nombre TEXT NOT NULL,
            inicio TEXT NOT NULL,
            ultimo_latido TEXT NOT NULL,
            fin TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_mangueras_tramo_activo
            ON mangueras_tramos(login_id) WHERE fin IS NULL;
        CREATE INDEX IF NOT EXISTS idx_mangueras_tramos_orden ON mangueras_tramos(orden_id);
        CREATE TABLE IF NOT EXISTS manguitos_colocaciones (
            orden_id TEXT PRIMARY KEY REFERENCES ordenes_produccion(id) ON DELETE CASCADE,
            inicio TEXT NOT NULL,
            fin TEXT
        );
        CREATE TABLE IF NOT EXISTS manguitos_tramos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            orden_id TEXT NOT NULL REFERENCES ordenes_produccion(id) ON DELETE CASCADE,
            login_id TEXT NOT NULL,
            operario_id TEXT NOT NULL,
            operario_nombre TEXT NOT NULL,
            inicio TEXT NOT NULL,
            ultimo_latido TEXT NOT NULL,
            fin TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_manguitos_tramo_activo
            ON manguitos_tramos(login_id) WHERE fin IS NULL;
        CREATE INDEX IF NOT EXISTS idx_manguitos_tramos_orden ON manguitos_tramos(orden_id);
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS agrupacion_series_config (
            archivo_excel TEXT PRIMARY KEY,
            series_activas INTEGER NOT NULL DEFAULT 1 CHECK (series_activas IN (0, 1))
        )
    """)
    cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agrupacion_series_excepciones'"
    )
    if cur.fetchone():
        cur.execute("""
            INSERT OR IGNORE INTO agrupacion_series_config (archivo_excel, series_activas)
            SELECT archivo_excel, 0 FROM agrupacion_series_excepciones GROUP BY archivo_excel
        """)
        cur.execute("DROP TABLE agrupacion_series_excepciones")
    conn.commit()

    _quitar_tope_numero_carros(conn)

    # Obtener columnas actuales de etiquetas_elementos
    cur.execute("PRAGMA table_info(etiquetas_elementos)")
    cols = {row[1] for row in cur.fetchall()}

    # Columnas que pueden faltar
    missing = []
    if 'sub_numero' not in cols:
        missing.append("ALTER TABLE etiquetas_elementos ADD COLUMN sub_numero INTEGER NOT NULL DEFAULT 0")
    if 'es_grupo_padre' not in cols:
        missing.append("ALTER TABLE etiquetas_elementos ADD COLUMN es_grupo_padre INTEGER NOT NULL DEFAULT 0")
    if 'grupo_serie' not in cols:
        missing.append("ALTER TABLE etiquetas_elementos ADD COLUMN grupo_serie TEXT")
    if 'numero_etiqueta_original' not in cols:
        missing.append("ALTER TABLE etiquetas_elementos ADD COLUMN numero_etiqueta_original INTEGER")
    if 'es_padre_manual' not in cols:
        missing.append("ALTER TABLE etiquetas_elementos ADD COLUMN es_padre_manual INTEGER NOT NULL DEFAULT 0")
    if 'sub_etiqueta' not in cols:
        # Sub-número impreso de un cable de serie en mazo (ver colisiones_etiquetas).
        # NULL = etiqueta de antes: las hojas ya impresas siguen cuadrando.
        missing.append("ALTER TABLE etiquetas_elementos ADD COLUMN sub_etiqueta INTEGER")

    for sql in missing:
        cur.execute(sql)
    conn.commit()

    # Comprobar si el UNIQUE constraint incluye sub_numero
    # (un ALTER TABLE añade la columna al SQL pero NO modifica el UNIQUE inline)
    cur.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='etiquetas_elementos'"
    )
    row = cur.fetchone()
    table_sql = row[0] if row else ''
    unique_match = re.search(r'UNIQUE\s*\(([^)]+)\)', table_sql, re.IGNORECASE)
    unique_cols = unique_match.group(1) if unique_match else ''
    needs_recreate = 'sub_numero' not in unique_cols

    if needs_recreate:
        # Recrear tabla con el UNIQUE correcto preservando datos
        cur.executescript("""
            BEGIN;
            CREATE TABLE etiquetas_elementos_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                archivo_excel TEXT NOT NULL,
                codigo_corte TEXT,
                orden_id TEXT,
                numero_etiqueta INTEGER NOT NULL,
                sub_numero INTEGER NOT NULL DEFAULT 0,
                es_grupo_padre INTEGER NOT NULL DEFAULT 0,
                grupo_serie TEXT,
                cod_cable TEXT NOT NULL,
                elemento TEXT NOT NULL,
                descripcion TEXT,
                seccion TEXT,
                longitud REAL,
                de_terminal TEXT,
                num_cables INTEGER DEFAULT 0,
                num_terminales INTEGER DEFAULT 0,
                fecha_generacion TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (orden_id) REFERENCES ordenes_produccion(id) ON DELETE CASCADE,
                UNIQUE(archivo_excel, numero_etiqueta, sub_numero)
            );
            INSERT OR IGNORE INTO etiquetas_elementos_new
                SELECT id, archivo_excel, codigo_corte, orden_id, numero_etiqueta,
                       COALESCE(sub_numero, 0), COALESCE(es_grupo_padre, 0),
                       grupo_serie, cod_cable, elemento, descripcion, seccion,
                       longitud, de_terminal, num_cables, num_terminales, fecha_generacion
                FROM etiquetas_elementos;
            DROP TABLE etiquetas_elementos;
            ALTER TABLE etiquetas_elementos_new RENAME TO etiquetas_elementos;
            CREATE INDEX IF NOT EXISTS idx_etiquetas_archivo ON etiquetas_elementos(archivo_excel);
            CREATE INDEX IF NOT EXISTS idx_etiquetas_codigo ON etiquetas_elementos(codigo_corte);
            CREATE INDEX IF NOT EXISTS idx_etiquetas_orden ON etiquetas_elementos(orden_id);
            CREATE INDEX IF NOT EXISTS idx_etiquetas_numero ON etiquetas_elementos(numero_etiqueta);
            CREATE INDEX IF NOT EXISTS idx_etiquetas_cable_elemento ON etiquetas_elementos(cod_cable, elemento);
            COMMIT;
        """)

    # Migración cable_colores.color_texto
    cur.execute("PRAGMA table_info(cable_colores)")
    cc_cols = {row[1] for row in cur.fetchall()}
    if cc_cols and 'color_texto' not in cc_cols:
        cur.execute("ALTER TABLE cable_colores ADD COLUMN color_texto TEXT")
        conn.commit()

    # Cables que se cortan a mano: aparte del color, que no tiene que ver
    cur.execute("""
        CREATE TABLE IF NOT EXISTS cables_corte_manual (
            cod_cable TEXT PRIMARY KEY,
            marcado_at TEXT
        )
    """)
    conn.commit()

    # Migración: tabla operarios (identificación controlada)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS operarios (
            id TEXT PRIMARY KEY,
            nombre TEXT NOT NULL,
            activo INTEGER DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_operarios_activo ON operarios(activo)")
    conn.commit()

    # Migración: tarjeta NFC por operario (login por tarjeta y confirmaciones
    # en el carro identificadas por operario, no por puesto).
    cur.execute("PRAGMA table_info(operarios)")
    op_cols = {row[1] for row in cur.fetchall()}
    if op_cols and 'tag_uid' not in op_cols:
        cur.execute("ALTER TABLE operarios ADD COLUMN tag_uid TEXT")
        conn.commit()
    if op_cols:
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_operarios_tag ON operarios(tag_uid)
            WHERE tag_uid IS NOT NULL AND activo = 1
        """)
        conn.commit()

    # Capturas RFID dirigidas: una captura temporal, de un solo uso, por lector.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS operario_tag_capturas (
            device_id TEXT PRIMARY KEY,
            operario_id TEXT NOT NULL,
            token TEXT NOT NULL UNIQUE,
            estado TEXT NOT NULL DEFAULT 'armada',
            uid TEXT,
            mensaje TEXT,
            expira_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_operario_tag_capturas_operario "
                "ON operario_tag_capturas(operario_id, created_at)")
    conn.commit()

    # Migración: permisos por operario (que módulos puede ver en /modules).
    # NULL = todos los modulos permitidos (asi nadie se queda fuera justo
    # tras esta migracion); '[]' explicito = ninguno. Ver
    # app/routes/base.py:modulos_permitidos_de().
    if op_cols and 'modulos_permitidos' not in op_cols:
        cur.execute("ALTER TABLE operarios ADD COLUMN modulos_permitidos TEXT")
        conn.commit()

    for columna, definicion in (
        ('clave_personal_hash', 'TEXT'),
        ('aprobar_mangueras', 'INTEGER NOT NULL DEFAULT 0'),
        ('clave_intentos', 'INTEGER NOT NULL DEFAULT 0'),
        ('clave_bloqueada_hasta', 'REAL NOT NULL DEFAULT 0'),
        # Código o número de empleado: sale en el report. NULL = aún sin poner.
        ('numero_empleado', 'TEXT'),
    ):
        if columna not in op_cols:
            cur.execute(f'ALTER TABLE operarios ADD COLUMN {columna} {definicion}')
    cur.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_operarios_numero_empleado
        ON operarios(numero_empleado) WHERE numero_empleado IS NOT NULL
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS mangueras_propuestas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            archivo TEXT NOT NULL,
            revision TEXT NOT NULL,
            autor_id TEXT NOT NULL,
            autor_nombre TEXT NOT NULL,
            creada_at TEXT NOT NULL,
            motivo TEXT NOT NULL,
            original_json TEXT NOT NULL,
            sugerido_json TEXT NOT NULL,
            original_excel BLOB NOT NULL,
            sugerido_excel BLOB NOT NULL,
            estado TEXT NOT NULL DEFAULT 'pendiente',
            responsable_id TEXT,
            responsable_nombre TEXT,
            resuelta_at TEXT,
            motivo_resolucion TEXT,
            backup TEXT
        )
    """)
    cur.execute('CREATE INDEX IF NOT EXISTS idx_mangueras_propuestas_estado '
                'ON mangueras_propuestas(estado, archivo)')
    # Migración: restaurar una propuesta aceptada (estado 'restaurada').
    cur.execute('PRAGMA table_info(mangueras_propuestas)')
    columnas_propuestas = {fila[1] for fila in cur.fetchall()}
    for columna in ('restaurada_por_id', 'restaurada_por_nombre', 'restaurada_at', 'motivo_restauracion'):
        if columna not in columnas_propuestas:
            cur.execute(f'ALTER TABLE mangueras_propuestas ADD COLUMN {columna} TEXT')

    # Migración: propuestas de engastado ("este terminal no se pone en este
    # cable"). Una propuesta por paquete; cada cable es una fila de
    # engastado_propuestas_cables. activo=1 = el '*' está puesto en ese archivo
    # y se hereda a la siguiente ED (ver app/engastado_bloqueos.py).
    cur.execute("""
        CREATE TABLE IF NOT EXISTS engastado_propuestas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            archivo TEXT NOT NULL,
            terminal TEXT NOT NULL,
            paquete TEXT NOT NULL,
            autor_id TEXT NOT NULL,
            autor_nombre TEXT NOT NULL,
            creada_at TEXT NOT NULL,
            motivo TEXT NOT NULL,
            estado TEXT NOT NULL DEFAULT 'pendiente',
            responsable_id TEXT,
            responsable_nombre TEXT,
            resuelta_at TEXT,
            motivo_resolucion TEXT,
            revertida_por TEXT,
            revertida_at TEXT,
            motivo_reversion TEXT
        )
    """)
    cur.execute('CREATE INDEX IF NOT EXISTS idx_engastado_propuestas_estado '
                'ON engastado_propuestas(estado, archivo)')
    cur.execute("""
        CREATE TABLE IF NOT EXISTS engastado_propuestas_cables (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            propuesta_id INTEGER NOT NULL REFERENCES engastado_propuestas(id) ON DELETE CASCADE,
            archivo TEXT NOT NULL,
            fila INTEGER,
            lado TEXT NOT NULL,
            terminal TEXT NOT NULL,
            cod_cable TEXT NOT NULL,
            cable_marca TEXT NOT NULL,
            elemento TEXT NOT NULL,
            serie TEXT NOT NULL DEFAULT '',
            activo INTEGER NOT NULL DEFAULT 0,
            resultado TEXT
        )
    """)
    cur.execute('CREATE INDEX IF NOT EXISTS idx_engastado_cables_archivo '
                'ON engastado_propuestas_cables(archivo, activo)')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_engastado_cables_propuesta '
                'ON engastado_propuestas_cables(propuesta_id)')
    conn.commit()

    # Migración: tabla sesiones_trabajo (bloqueo de paquetes concurrente)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sesiones_trabajo (
            id TEXT PRIMARY KEY,
            maquina_id TEXT NOT NULL,
            terminal_codigo TEXT NOT NULL,
            archivo_excel TEXT NOT NULL,
            carro_numero TEXT,
            paquetes_json TEXT NOT NULL DEFAULT '[]',
            timestamp_inicio TEXT NOT NULL DEFAULT (datetime('now')),
            activo INTEGER NOT NULL DEFAULT 1
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sesiones_maquina ON sesiones_trabajo(maquina_id)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sesiones_activas ON sesiones_trabajo(activo)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sesiones_terminal ON sesiones_trabajo(terminal_codigo)")
    # orden_id: el bloqueo solo vale dentro de la misma orden (que es de un solo
    # bono). Sin él, dos bonos con un paquete del mismo nombre se bloqueaban.
    cur.execute("PRAGMA table_info(sesiones_trabajo)")
    st_cols = {row[1] for row in cur.fetchall()}
    if 'orden_id' not in st_cols:
        cur.execute("ALTER TABLE sesiones_trabajo ADD COLUMN orden_id TEXT")
    # ultimo_latido: el puesto avisa cada minuto de que sigue ahí. Sin él, un PC
    # apagado a mitad dejaba sus paquetes bloqueados hasta que alguien los
    # liberaba a mano (ver SesionTrabajoRepository.caducar_sesiones).
    if 'ultimo_latido' not in st_cols:
        cur.execute("ALTER TABLE sesiones_trabajo ADD COLUMN ultimo_latido TEXT")
    conn.commit()

    # Migración: identificación del puesto en la pantalla del carro
    # (boton = pulsador 1-7, tag_uid = tarjeta NFC)
    cur.execute("PRAGMA table_info(puestos)")
    p_cols = {row[1] for row in cur.fetchall()}
    if p_cols and 'boton' not in p_cols:
        cur.execute("ALTER TABLE puestos ADD COLUMN boton INTEGER")
        conn.commit()
    if p_cols and 'tag_uid' not in p_cols:
        cur.execute("ALTER TABLE puestos ADD COLUMN tag_uid TEXT")
        conn.commit()
    if p_cols and 'ip_fija' not in p_cols:
        cur.execute("ALTER TABLE puestos ADD COLUMN ip_fija TEXT")
        conn.commit()
    if p_cols and 'modulo' not in p_cols:
        cur.execute("ALTER TABLE puestos ADD COLUMN modulo TEXT DEFAULT 'engastado'")
        conn.commit()
    # Puestos versatiles: el boton de la pantalla de login los pasa a
    # manguitos y mangueras (ver puestos.py:modo_del_puesto).
    if p_cols and 'modo' not in p_cols:
        cur.execute("ALTER TABLE puestos ADD COLUMN modo TEXT")
        conn.commit()
    if p_cols:
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_puestos_boton ON puestos(boton)
            WHERE boton IS NOT NULL AND activo = 1
        """)
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_puestos_tag ON puestos(tag_uid)
            WHERE tag_uid IS NOT NULL AND activo = 1
        """)
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_puestos_ip ON puestos(ip_fija)
            WHERE ip_fija IS NOT NULL AND activo = 1
        """)
        conn.commit()

    # Migración: tabla operario_logins (login exclusivo de operarios en engastado)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS operario_logins (
            id TEXT PRIMARY KEY,
            operario_nombre TEXT NOT NULL,
            timestamp_login TEXT NOT NULL DEFAULT (datetime('now')),
            ultimo_latido TEXT NOT NULL DEFAULT (datetime('now')),
            activo INTEGER NOT NULL DEFAULT 1
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_operario_logins_activo ON operario_logins(activo)")
    cur.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_operario_logins_nombre_activo
        ON operario_logins(operario_nombre) WHERE activo = 1
    """)
    conn.commit()

    # Migración: puesto_id en operario_logins. Cuando el login viene de un
    # lector RFID asignado a un puesto (Admin -> Lectores RFID), se guarda
    # aquí para que el navegador (que solo sondea /api/operarios/logins) sepa
    # a qué puesto saltar sin que el operario tenga que elegirlo a mano.
    try:
        cur.execute("ALTER TABLE operario_logins ADD COLUMN puesto_id TEXT")
        conn.commit()
    except Exception:
        pass  # ya existe

    # Migración: modulo en operario_logins. Un lector RFID puede estar
    # asignado a un PUESTO (engastado) o directamente a un MODULO
    # (mangueras/manguitos, que no tienen puestos). Se guarda aquí para que
    # el PC sepa si un login es "suyo" sondeando por modulo en vez de por
    # puesto. Ver app/routes/operarios.py:api_operario_logins_get.
    try:
        cur.execute("ALTER TABLE operario_logins ADD COLUMN modulo TEXT")
        conn.commit()
    except Exception:
        pass  # ya existe

    # Migración: pc_ip en operario_logins. Dos PCs del mismo modulo (dos
    # puestos de mangueras/manguitos) adoptaban los dos el login de cualquier
    # lector del modulo. Si el lector esta casado con la IP de su PC, el login
    # la lleva y solo ese PC lo ve. NULL = todo el modulo, como antes.
    try:
        cur.execute("ALTER TABLE operario_logins ADD COLUMN pc_ip TEXT")
        conn.commit()
    except Exception:
        pass  # ya existe

    # Migración: tabla pc_equipos (identidad de cada PC por IP).
    # La red de planta tiene IPs fijas (sin DHCP), asi que la IP identifica
    # al equipo mejor que una cookie: sobrevive a borrar la cache y a cambiar
    # de navegador. Se rellena sola al configurar el PC en /puesto/seleccionar.
    # modulo = engastado | mangueras | manguitos; puesto_id solo aplica a
    # engastado (mangueras y manguitos NO tienen puestos).
    cur.execute("""
        CREATE TABLE IF NOT EXISTS pc_equipos (
            ip         TEXT PRIMARY KEY,
            modulo     TEXT NOT NULL DEFAULT 'engastado',
            puesto_id  TEXT,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    conn.commit()

    # Migración: tabla terminales_imagenes (iconos/fotos de cada terminal)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS terminales_imagenes (
            terminal_codigo TEXT PRIMARY KEY,
            imagen_data     TEXT NOT NULL,
            updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    conn.commit()

    # Migración: tabla terminales_gavetas (ubicación física del terminal)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS terminales_gavetas (
            terminal_codigo TEXT PRIMARY KEY,
            gaveta          TEXT NOT NULL,
            led             INTEGER,
            updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    conn.commit()

    # Migración: columna 'led' en terminales_gavetas (pick-to-light). Las
    # instalaciones anteriores tienen la tabla sin ella; NULL = gaveta sin luz.
    cur.execute("PRAGMA table_info(terminales_gavetas)")
    gav_cols = {row[1] for row in cur.fetchall()}
    if gav_cols and 'led' not in gav_cols:
        cur.execute("ALTER TABLE terminales_gavetas ADD COLUMN led INTEGER")
        conn.commit()

    # Migración: pick_to_light_canales sustituye a terminales_gavetas.led.
    #
    # La vieja tabla guardaba (terminal -> gaveta+led) sin saber a que puesto
    # pertenecia ese numero: dos puestos con LED 1 se confundian entre si en
    # cuanto hubiera mas de un lector con gavetas. La nueva tabla guarda la
    # asignacion por (puesto, canal), que es lo que de verdad representa el
    # hardware (cada placa tiene su propia numeracion 1..N). 'activo' en vez
    # de borrar de verdad: reasignar un canal conserva el historico sin que
    # el indice unico de "activo" lo bloquee.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS pick_to_light_canales (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            puesto_id       TEXT NOT NULL REFERENCES puestos(id) ON DELETE CASCADE,
            canal           INTEGER NOT NULL,
            terminal_codigo TEXT NOT NULL,
            etiqueta_gaveta TEXT NOT NULL,
            uid_rfid        TEXT,
            activo          INTEGER NOT NULL DEFAULT 1,
            created_at      TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    cur.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_ptl_canal_activo
        ON pick_to_light_canales(puesto_id, canal) WHERE activo = 1
    """)
    cur.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_ptl_terminal_activo
        ON pick_to_light_canales(puesto_id, terminal_codigo) WHERE activo = 1
    """)
    cur.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_ptl_uid_activo
        ON pick_to_light_canales(uid_rfid) WHERE activo = 1 AND uid_rfid IS NOT NULL
    """)
    conn.commit()

    # Migración: columna uid_rfid_2 en pick_to_light_canales (kanban de doble
    # caja). Cada canal admite ahora DOS etiquetas RFID -- una por caja fisica
    # del sistema de doble caja -- y cualquiera de las dos vale como valida
    # para ese canal/terminal. Mismo indice unico parcial que uid_rfid, para
    # que un UID no pueda repetirse ni entre canales ni entre la caja 1 y la
    # caja 2 de canales distintos.
    cur.execute("PRAGMA table_info(pick_to_light_canales)")
    ptl_cols = {row[1] for row in cur.fetchall()}
    if ptl_cols and 'uid_rfid_2' not in ptl_cols:
        cur.execute("ALTER TABLE pick_to_light_canales ADD COLUMN uid_rfid_2 TEXT")
        conn.commit()
    cur.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_ptl_uid2_activo
        ON pick_to_light_canales(uid_rfid_2) WHERE activo = 1 AND uid_rfid_2 IS NOT NULL
    """)
    conn.commit()

    # Migración: columna 'tipo' en pick_to_light_canales. Hasta ahora todo
    # canal era un terminal de verdad (validado contra maquinas_terminales);
    # con la trazabilidad RFID de herramientas manuales, un canal puede llevar
    # en vez de eso el nombre libre de una herramienta, sin máquina detrás.
    # DEFAULT 'terminal' hace que las filas existentes no cambien de sentido.
    cur.execute("PRAGMA table_info(pick_to_light_canales)")
    ptl_cols = {row[1] for row in cur.fetchall()}
    if ptl_cols and 'tipo' not in ptl_cols:
        cur.execute("ALTER TABLE pick_to_light_canales ADD COLUMN "
                    "tipo TEXT NOT NULL DEFAULT 'terminal'")
        conn.commit()

    # Migra lo que ya hubiera en terminales_gavetas.led, resolviendo el puesto
    # via la maquina a la que este asignado el terminal. INSERT OR IGNORE hace
    # esto idempotente entre reinicios y no pisa una asignacion que el admin
    # ya haya tocado desde la consola nueva (el indice unico de terminal activo
    # ya estaria ocupado por la version editada).
    cur.execute("""
        SELECT tg.terminal_codigo, tg.gaveta, tg.led, m.puesto_id
        FROM terminales_gavetas tg
        JOIN maquinas_terminales mt ON mt.terminal_codigo = tg.terminal_codigo AND mt.activo = 1
        JOIN maquinas m ON m.id = mt.maquina_id
        WHERE tg.led IS NOT NULL
    """)
    for terminal_codigo, gaveta, led, puesto_id in cur.fetchall():
        cur.execute("""
            INSERT OR IGNORE INTO pick_to_light_canales
                (puesto_id, canal, terminal_codigo, etiqueta_gaveta)
            VALUES (:puesto_id, :canal, :terminal, :gaveta)
        """, {'puesto_id': puesto_id, 'canal': led, 'terminal': terminal_codigo, 'gaveta': gaveta})
    conn.commit()

    # Terminales con led pero SIN maquina asignada: no se puede saber su
    # puesto, asi que no se migran solos. Queda constancia en el log de
    # arranque para revisarlos a mano desde Admin -> Pick-to-Light.
    cur.execute("""
        SELECT tg.terminal_codigo FROM terminales_gavetas tg
        WHERE tg.led IS NOT NULL
          AND tg.terminal_codigo NOT IN (
              SELECT terminal_codigo FROM maquinas_terminales WHERE activo = 1
          )
    """)
    huerfanos = [r[0] for r in cur.fetchall()]
    if huerfanos:
        logging.getLogger(__name__).warning(
            'MIGRACIÓN PENDIENTE Pick-to-Light: %d terminal(es) con LED pero sin máquina '
            'asignada, no se pudieron migrar a pick_to_light_canales: %s',
            len(huerfanos), ', '.join(huerfanos))

    # Migración: pick_to_light_incidencias (historial de incidencias del
    # Pick-to-Light: UID incorrecto, bypass/timeout de RFID, canal cruzado en
    # la prueba guiada, micro sin respuesta). Trazabilidad simple, no crítica
    # para la operativa: por eso no se para el arranque si algo aquí falla.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS pick_to_light_incidencias (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            puesto_id       TEXT,
            canal           INTEGER,
            terminal_codigo TEXT,
            tipo            TEXT NOT NULL,
            detalle         TEXT,
            created_at      TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_ptl_incidencias_puesto
        ON pick_to_light_incidencias(puesto_id, created_at)
    """)
    conn.commit()

    # Migración: columnas tipo_operacion y pdf_instrucciones en maquinas
    cur.execute("PRAGMA table_info(maquinas)")
    maq_cols = {row[1] for row in cur.fetchall()}
    if maq_cols:
        if 'tipo_operacion' not in maq_cols:
            cur.execute("ALTER TABLE maquinas ADD COLUMN tipo_operacion TEXT NOT NULL DEFAULT 'MANUAL'")
        if 'pdf_instrucciones' not in maq_cols:
            cur.execute("ALTER TABLE maquinas ADD COLUMN pdf_instrucciones TEXT")
        if 'lleva_regulacion' not in maq_cols:
            cur.execute("ALTER TABLE maquinas ADD COLUMN lleva_regulacion INTEGER NOT NULL DEFAULT 0")
        if 'pdf_regulacion' not in maq_cols:
            cur.execute("ALTER TABLE maquinas ADD COLUMN pdf_regulacion TEXT")
        # Matricula y etiqueta RFID (app/routes/maquinas_rfid.py). Unicas solo
        # entre las activas: una maquina dada de baja libera las dos.
        if 'matricula' not in maq_cols:
            cur.execute("ALTER TABLE maquinas ADD COLUMN matricula TEXT")
        if 'tag_uid' not in maq_cols:
            cur.execute("ALTER TABLE maquinas ADD COLUMN tag_uid TEXT")
        # Mes hasta el que vale la inspeccion periodica (AAAA-MM), entero.
        # NULL = sin anotar. La 1.30.0 la guardaba con dia: se queda con su mes.
        if 'inspeccion_valida_hasta' not in maq_cols:
            cur.execute("ALTER TABLE maquinas ADD COLUMN inspeccion_valida_hasta TEXT")
        cur.execute("UPDATE maquinas SET inspeccion_valida_hasta = SUBSTR(inspeccion_valida_hasta, 1, 7) "
                    "WHERE LENGTH(inspeccion_valida_hasta) = 10")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_maquinas_matricula ON maquinas(matricula) "
                    "WHERE matricula IS NOT NULL AND activo = 1")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_maquinas_tag ON maquinas(tag_uid) "
                    "WHERE tag_uid IS NOT NULL AND activo = 1")
        conn.commit()

    # Migración: tabla terminales_stock (stock de terminales por pedido)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS terminales_stock (
            terminal_codigo TEXT PRIMARY KEY,
            stock_actual    INTEGER NOT NULL DEFAULT 0,
            stock_minimo    INTEGER NOT NULL DEFAULT 0,
            notas           TEXT,
            updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    conn.commit()

    # Migración: tabla esp32_ips (IP fija de cada placa ESP32).
    # La red de planta no tiene DHCP, asi que cada placa lleva su IP grabada
    # en el firmware; aqui se registra cual tiene cada una (device_id = MAC)
    # para no repetirlas y poder reflashear sin recordarlas a mano.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS esp32_ips (
            device_id  TEXT PRIMARY KEY,
            tipo       TEXT NOT NULL DEFAULT 'display',
            nombre     TEXT,
            ip         TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    # UNIQUE sobre la IP: la unicidad se valida antes de escribir, pero el
    # indice la garantiza tambien si dos flasheos coinciden en el tiempo.
    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_esp32_ips_ip ON esp32_ips(ip)")
    conn.commit()

    # Migración: tabla terminales_ignorados (terminales desactivados de la vista)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS terminales_ignorados (
            terminal_codigo TEXT PRIMARY KEY,
            created_at      TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    conn.commit()

    # Migración: índice UNIQUE en proyectos.carro_asignado.
    # Antes era un índice simple (solo para rendimiento); ahora es UNIQUE para
    # que la BD garantice que ningún carro puede asignarse a dos proyectos a
    # la vez. El partial index (WHERE IS NOT NULL) permite que múltiples
    # proyectos queden sin carro asignado (NULL), que es el comportamiento
    # correcto. Antes de recrearlo, comprueba que no haya datos duplicados:
    # si los hay, deja el índice no-único y el administrador deberá resolverlos
    # antes de reiniciar (el arranque no se interrumpe).
    cur.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_proyectos_carro'"
    )
    row = cur.fetchone()
    idx_carro_sql = (row[0] or '') if row else ''
    if 'UNIQUE' not in idx_carro_sql.upper():
        cur.execute("""
            SELECT COUNT(*) FROM (
                SELECT carro_asignado FROM proyectos
                WHERE carro_asignado IS NOT NULL
                GROUP BY carro_asignado
                HAVING COUNT(*) > 1
            )
        """)
        duplicados_carro = cur.fetchone()[0]
        if duplicados_carro == 0:
            cur.execute("DROP INDEX IF EXISTS idx_proyectos_carro")
            cur.execute("""
                CREATE UNIQUE INDEX idx_proyectos_carro
                ON proyectos(carro_asignado)
                WHERE carro_asignado IS NOT NULL
            """)
            conn.commit()
        else:
            import logging as _logging
            _logging.getLogger(__name__).warning(
                'MIGRACIÓN PENDIENTE: hay %d carros duplicados en proyectos.carro_asignado; '
                'resuélvelos manualmente antes de reiniciar para aplicar la restricción UNIQUE.',
                duplicados_carro,
            )

    _migrar_ensayos_traccion(cur)
    from app.calibracion import migrar as _migrar_calibracion
    _migrar_calibracion(cur)
    from app.embalaje import SQL_MIGRACION as _sql_embalaje, migrar_columnas as _migrar_embalaje
    cur.executescript(_sql_embalaje)
    _migrar_embalaje(cur)
    from app.formacion import SQL_MIGRACION as _sql_formacion
    cur.executescript(_sql_formacion)
    conn.commit()
    conn.close()

    # Órdenes con el número repetido que se crearon antes de impedirlo. Va lo
    # último (necesita todas las tablas) y nunca para el arranque.
    try:
        from app.ordenes_duplicadas import limpiar
        limpiar(db_path, logging.getLogger(__name__))
    except Exception:
        logging.getLogger(__name__).exception('No se pudieron revisar las ordenes duplicadas')


def _migrar_ensayos_traccion(cur):
    """Tablas del módulo Ensayos de tracción (ver app/ensayos.py).

    ensayo_frecuencia NULL = la máquina no pide ensayo: así, al desplegar, nada
    cambia en planta hasta que alguien configura cada máquina a propósito.
    """
    cur.execute("PRAGMA table_info(maquinas)")
    maq_cols = {row[1] for row in cur.fetchall()}
    if maq_cols and 'ensayo_frecuencia' not in maq_cols:
        cur.execute("ALTER TABLE maquinas ADD COLUMN ensayo_frecuencia TEXT")

    cur.execute("PRAGMA table_info(maquinas_terminales)")
    mt_cols = {row[1] for row in cur.fetchall()}
    if mt_cols and 'matriz_id' not in mt_cols:
        cur.execute("ALTER TABLE maquinas_terminales ADD COLUMN matriz_id TEXT")

    # La captura armada del lector sirve también para que un supervisor pase
    # su tarjeta tras un NOK sin que el lector le haga login como operario.
    cur.execute("PRAGMA table_info(operario_tag_capturas)")
    cap_cols = {row[1] for row in cur.fetchall()}
    if cap_cols and 'tipo' not in cap_cols:
        cur.execute("ALTER TABLE operario_tag_capturas ADD COLUMN tipo TEXT NOT NULL DEFAULT 'registro'")
    if cap_cols and 'ref' not in cap_cols:
        cur.execute("ALTER TABLE operario_tag_capturas ADD COLUMN ref TEXT")

    cur.executescript("""
        -- Matrices (aplicadores) de cada máquina. No se mueven de máquina.
        CREATE TABLE IF NOT EXISTS matrices (
            id         TEXT PRIMARY KEY,
            maquina_id TEXT NOT NULL,
            nombre     TEXT NOT NULL,
            codigo     TEXT,
            activo     INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_matrices_maquina ON matrices(maquina_id);

        -- Fuerza mínima de arranque. terminal_codigo '' = genérica de la sección
        -- (no NULL: el UNIQUE de SQLite no considera iguales dos NULL).
        CREATE TABLE IF NOT EXISTS ensayos_especificaciones (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            terminal_codigo TEXT NOT NULL DEFAULT '',
            seccion         TEXT NOT NULL,
            fuerza_min_n    REAL NOT NULL,
            norma           TEXT,
            instrucciones   TEXT,
            updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(terminal_codigo, seccion)
        );

        -- Registro de auditoría: ensayos, regulaciones y decisiones del
        -- supervisor. Solo se añade: los triggers impiden modificar o borrar.
        -- Los nombres y la fuerza exigida se guardan copiados, para que el
        -- registro siga diciendo lo mismo aunque luego cambie la configuración.
        CREATE TABLE IF NOT EXISTS ensayos_traccion (
            id              TEXT PRIMARY KEY,
            tipo            TEXT NOT NULL CHECK (tipo IN ('ensayo', 'regulacion', 'decision')),
            fecha           TEXT NOT NULL,
            maquina_id      TEXT NOT NULL,
            maquina_nombre  TEXT,
            matriz_id       TEXT,
            matriz_nombre   TEXT,
            puesto_id       TEXT,
            terminal_codigo TEXT,
            seccion         TEXT,
            operario        TEXT,
            bono            TEXT,
            orden_id        TEXT,
            motivo          TEXT,
            fuerza_n        REAL,
            fuerza_min_n    REAL,
            norma           TEXT,
            resultado       TEXT CHECK (resultado IS NULL OR resultado IN ('OK', 'NOK')),
            origen          TEXT,
            ref_id          TEXT,
            decision        TEXT CHECK (decision IS NULL OR decision IN ('repetir', 'continuar')),
            supervisor      TEXT,
            supervisor_via  TEXT,
            comentario      TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_ensayos_maquina_fecha ON ensayos_traccion(maquina_id, fecha);
        CREATE INDEX IF NOT EXISTS idx_ensayos_fecha ON ensayos_traccion(fecha);

        CREATE TRIGGER IF NOT EXISTS ensayos_traccion_sin_update
        BEFORE UPDATE ON ensayos_traccion
        BEGIN SELECT RAISE(ABORT, 'ensayos_traccion es un registro de auditoria: no se modifica'); END;

        CREATE TRIGGER IF NOT EXISTS ensayos_traccion_sin_delete
        BEFORE DELETE ON ensayos_traccion
        BEGIN SELECT RAISE(ABORT, 'ensayos_traccion es un registro de auditoria: no se borra'); END;
    """)


def create_app(config_class=Config):
    """
    Factory de aplicación Flask
    
    Args:
        config_class: Clase de configuración a usar
    
    Returns:
        Instancia de Flask configurada
    """
    # Rutas absolutas para templates y static (están en raíz del proyecto)
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    template_dir = os.path.join(base_dir, 'templates')
    static_dir = os.path.join(base_dir, 'static')
    
    app = Flask(__name__, 
                template_folder=template_dir,
                static_folder=static_dir)
    app.config.from_object(config_class)

    # Crear directorios necesarios (data, uploads, logs, ...)
    if hasattr(config_class, 'init_app'):
        config_class.init_app(app)

    from app.maintenance import instalar_guardia
    instalar_guardia(app)

    # Configurar logging hacia fichero con rotación
    _configurar_logging(app)

    # Aviso si esta instalación todavía no tiene PIN de administración fijado
    # (ni por .env ni por data/admin_pin.json). No es una brecha: la primera
    # visita a /admin obliga a fijarlo antes de dejar pasar (ver
    # app/auth.py:requiere_pin_admin), esto es solo informativo.
    from app.auth import proteccion_activa
    with app.app_context():
        if not proteccion_activa():
            aviso = ("Este PC todavia no tiene PIN de administracion: se pedira fijar "
                     "uno al entrar por primera vez en /admin.")
            app.logger.info(aviso)

    # Inicializar base de datos
    from repositories import init_db
    db = init_db(app)

    # Aplicar migraciones pendientes
    db_path = app.config.get('DB_PATH', '')
    if db_path and os.path.exists(db_path):
        _apply_migrations(db_path)

    # Guardar extensión DB en app
    app.extensions['db'] = db

    # Observabilidad: peticiones lentas al log + carga por endpoint. Registra
    # su ruta de diagnóstico directamente en `app`, no en el blueprint 'main'
    # (éste todavía no existe: lo crea routes.init_routes() más abajo).
    from app.observabilidad import instalar as _instalar_observabilidad
    _instalar_observabilidad(app)

    # Registrar blueprints/rutas
    from app import routes
    routes.init_routes(app)

    # En PythonAnywhere la web es privada: sin acceso solo se ve la
    # Visualización (app/acceso_paw.py). En planta no hace nada.
    from app.acceso_paw import instalar as _instalar_acceso_paw
    _instalar_acceso_paw(app)

    # Etiquetas de herramienta puestas a mano en un canal del PTL antes de que
    # subieran solas a su máquina (app/routes/maquinas_rfid.py). Nunca para el
    # arranque.
    try:
        from app.routes.maquinas_rfid import subir_etiquetas_pendientes
        with app.app_context():
            for nombre in subir_etiquetas_pendientes():
                app.logger.info('Etiqueta RFID del pick-to-light copiada a la maquina %s', nombre)
    except Exception:
        app.logger.exception('No se pudieron copiar las etiquetas del pick-to-light a sus maquinas')

    _versionar_estaticos(app)
    _instalar_cabeceras_seguridad(app)

    # Version semantica (X.Y.Z) disponible en toda plantilla como
    # {{ version_app }}, para la insignia de _version_badge.html.
    from app.version import actual as _version_actual

    @app.context_processor
    def _inyectar_version():
        from flask import has_request_context, request
        from app.formacion import de_la_pagina
        from app.espejo_paw import meta_recibida
        return {'version_app': _version_actual(),
                'modo_demo': bool(app.config.get('MODO_DEMO')),
                'espejo_paw': meta_recibida(app),
                'tutoriales_pagina': de_la_pagina(request.path) if has_request_context() else []}

    # Modo práctica: la gemela con la copia de la planta (ver app/demo.py).
    from app import demo as _demo
    _demo.instalar(app)

    # Handler global para excepciones no controladas
    @app.errorhandler(Exception)
    def _manejar_excepcion_no_controlada(e):
        # Las HTTPException (404, 405, 400 abortados, ...) pasan sin tocar
        if isinstance(e, HTTPException):
            return e
        error_id = uuid.uuid4().hex[:8]
        app.logger.exception(f"[{error_id}] Excepción no controlada: {e}")
        return jsonify({
            'success': False,
            'message': f'Error interno del servidor (ref: {error_id})'
        }), 500

    return app


def _instalar_cabeceras_seguridad(app):
    """Añade defensas HTTP que no interfieren con la operativa en la LAN.

    No se impone HSTS porque muchas instalaciones de planta sirven por HTTP.
    Tampoco se fija una CSP global: las pantallas heredadas todavía contienen
    scripts y estilos inline y bloquearlos dejaría puestos sin servicio.
    """
    @app.after_request
    def _cabeceras_seguridad(response):
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'DENY')
        response.headers.setdefault('Referrer-Policy', 'same-origin')
        response.headers.setdefault(
            'Permissions-Policy',
            'camera=(), microphone=(), geolocation=(), payment=()'
        )
        # Solo anunciar HSTS cuando el administrador ha optado por cookies
        # HTTPS; enviarlo en la instalación HTTP de planta sería perjudicial.
        if app.config.get('SESSION_COOKIE_SECURE'):
            response.headers.setdefault(
                'Strict-Transport-Security', 'max-age=31536000; includeSubDomains'
            )
        return response


def _versionar_estaticos(app):
    """Cuelga la fecha del fichero de cada URL de /static/.

    Flask sirve los estaticos con 12 horas de cache. Sin nada que distinga una
    version de otra, desplegar un cambio de JS o CSS no lo hace llegar: el
    navegador sigue con el fichero que ya tenia y la pagina se comporta como
    antes del cambio. En planta eso se lee como "no funciona", y peor aun, se
    mezcla: el HTML viene del servidor (fresco) y el JS de la cache (viejo),
    asi que media pantalla es nueva y la otra media no.

    Se venia parcheando a mano poniendo ?v=13 detras de algunos ficheros, que
    hay que acordarse de subir uno a uno. Con la fecha de modificacion en la
    URL, un fichero nuevo es una URL nueva y el navegador lo pide solo, sin
    que nadie tenga que acordarse de nada ni pulsar Ctrl+F5.
    """
    @app.url_defaults
    def _anadir_version(endpoint, values):
        if endpoint != 'static' or 'filename' not in values or 'v' in values:
            return
        try:
            ruta = os.path.join(app.static_folder, values['filename'])
            values['v'] = int(os.stat(ruta).st_mtime)
        except OSError:
            pass   # fichero que no esta: que falle el 404, no el render


def _configurar_logging(app):
    """Configura un RotatingFileHandler hacia Config.LOG_FILE."""
    log_file = app.config.get('LOG_FILE')
    log_level = getattr(logging, str(app.config.get('LOG_LEVEL', 'INFO')).upper(), logging.INFO)

    if not log_file:
        return

    # Asegurar que el directorio de logs existe
    os.makedirs(os.path.dirname(log_file), exist_ok=True)

    # Evitar añadir el handler más de una vez (p.ej. con el reloader)
    ya_configurado = any(
        isinstance(h, RotatingFileHandler) and getattr(h, 'baseFilename', None) == os.path.abspath(log_file)
        for h in app.logger.handlers
    )
    if ya_configurado:
        return

    handler = RotatingFileHandler(log_file, maxBytes=2_000_000, backupCount=5, encoding='utf-8')
    handler.setLevel(log_level)
    handler.setFormatter(logging.Formatter(
        '%(asctime)s [%(levelname)s] %(module)s: %(message)s'
    ))
    app.logger.addHandler(handler)
    app.logger.setLevel(log_level)
