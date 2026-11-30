"""
Pick-to-light de gavetas: enciende la luz del cajon del terminal elegido.

El operario elige un terminal en engastado y se le enciende en verde el LED de
su gaveta; al sacarla, la placa lo confirma y la app le muestra los paquetes.
El hardware cuelga de la MISMA ESP32 del lector RFID del puesto (esquema en
esp32/HARDWARE_PLACA_MASTER.md), asi que aqui no hay ningun tipo de
dispositivo nuevo: se reaprovecha el registro de Admin -> Lectores RFID.

Dos decisiones que explican la forma de este fichero:

- **El servidor EMPUJA a la placa**, no al reves. La luz tiene que encenderse
  en el mismo gesto del dedo, y la IP de cada placa ya la conoce el servidor
  por el latido del OTA. De paso, si la placa no contesta se sabe al instante
  y la app puede seguir sin luz en vez de esperar a un sondeo.

- **Nada de esto puede bloquear al operario.** Sin gaveta, sin lector asignado
  o con la placa desenchufada, todos los endpoints responden 200 con
  `activo: False` y un motivo legible. Un 500 aqui pararia el trabajo por una
  bombilla.
"""
import http.client
import json
import os
import time
import uuid
from datetime import datetime

from flask import request, jsonify, current_app
from sqlalchemy import text

from app.auth import requiere_pin_admin
from app.estado_json import cargar, guardar, actualizar
from app.routes.base import bp, db, error_interno

PUERTO_PLACA = 80          # el mini servidor HTTP de esp32/lib/gavetas.py
TIMEOUT_PLACA = 1.5        # segundos: en LAN sobra, y un corte se nota ya
TIMEOUT_PLACA_PROBAR = 4.0 # 'probar' es una accion de admin sin prisa: la
                           # placa lee los expansores I2C antes de responder
                           # y eso a veces tarda mas que el timeout normal
RUTA_PLACA = '/gaveta'
MAX_EVENTOS_PUESTO = 20    # historial corto por puesto, para no crecer sin fin

# Desde PythonAnywhere no se puede empujar la orden a la placa (ver
# _backend_pythonanywhere): la unica confirmacion de que la luz se ha
# encendido DE VERDAD llega por el sondeo periodico de la placa, que solo
# manda 'led=' cuando gavetas.encender() tuvo exito real (con tira WS2813
# conectada). En vez de asumir 'activo:true' a ciegas, se espera un tiempo
# prudencial a esa confirmacion antes de responder.
#
# OJO con este numero: NO es "lo que tarda la placa". El sondeo de la placa es
# adaptativo (lector_puesto.py: 750 ms con gaveta encendida, GAVETA_POLL_IDLE_MS
# = 4 s en reposo, y backoff hasta 15 s si falla), y al elegir terminal la placa
# esta justo en reposo. Ademas hacen falta DOS vueltas: una para que recoja la
# orden y otra para que avise con 'led='. O sea que esta espera se queda corta a
# proposito: esperar aqui los ~8 s del caso malo seria dejar al operario mirando
# una pantalla parada. Lo que cubre el resto es 'pendiente' (ver /encender): la
# respuesta sale ya, y el modal espera la confirmacion con el sondeo que el
# navegador hace igualmente cada 500 ms. Subir este numero no arregla nada que
# no arregle ya 'pendiente'; solo bloquea mas rato.
ESPERA_CONFIRMACION_PAW_S = 2.5
PAUSA_CONFIRMACION_PAW_S = 0.25

# Margen de 'last_seen' para dar una placa por viva. El mismo 90 s que usan
# Admin -> Lectores RFID y _terminales_del_puesto: el latido va cada 60 s.
MARGEN_PLACA_VIVA_S = 90

# Cuanto se considera que un puesto esta "atendido" desde el ultimo aviso del
# navegador. Mientras lo este, el sondeo de la placa va rapido (ver 'prisa' en
# api_pick_to_light_orden y GAVETA_POLL_IDLE_MS en lector_puesto.py): en reposo
# la placa sondea cada 4 s, y esa espera es la que hacia que la gaveta tardara
# en encenderse despues de elegir terminal. Con nadie delante no cambia nada:
# sin avisos recientes la placa se queda en su sondeo lento de siempre.
ATENCION_S = 120


# ==================== ESTADO COMPARTIDO ====================

def _estado_file():
    base = current_app.config.get('DATA_DIR') or os.path.join(
        os.path.dirname(current_app.root_path), 'data')
    return os.path.join(base, 'pick_to_light_estado.json')


def _estado_cargar():
    return cargar(_estado_file(), {})


def _estado_guardar(estado):
    guardar(_estado_file(), estado)


def _estado_actualizar(fn):
    """read-modify-write atómico del estado del pick-to-light (todos los
    puestos). 'fn' recibe el dict {puesto_id: {...}} y lo modifica in situ."""
    return actualizar(_estado_file(), {}, fn)


# ==================== PRUEBAS POR SONDEO ====================
#
# Los comandos de prueba se empujan a la placa por su puerto 80, que es
# instantaneo pero solo funciona si el servidor puede abrir una conexion hacia
# su IP. Desde PythonAnywhere no puede: la placa vive en una IP privada y el
# intento muere con ConnectionRefusedError.
#
# Para ese caso el comando se deja aqui aparcado, la placa lo recoge en su
# sondeo (cada 750 ms) y devuelve el resultado por otra peticion. Es el mismo
# camino que ya usan encender/probar, pero de ida y vuelta: 'test_micros' no
# sirve de nada si no vuelve la lista de gavetas.
#
# Se guarda por device_id, no por puesto: mientras se prueba el cableado el
# lector puede no estar asignado a ningun puesto todavia.

def _test_file():
    base = current_app.config.get('DATA_DIR') or os.path.join(
        os.path.dirname(current_app.root_path), 'data')
    return os.path.join(base, 'pick_to_light_test.json')


def _test_cargar():
    return cargar(_test_file(), {})


def _test_guardar(datos):
    guardar(_test_file(), datos)


def _test_encolar(device_id, comando):
    """Aparca un comando para que la placa lo recoja en su sondeo.

    Devuelve el numero de secuencia con el que preguntar por el resultado. El
    resultado anterior se borra: si no, el panel leeria el de la prueba de
    antes y diria que ya esta hecha.
    """
    seq_ref = {}

    def _encolar(todo):
        entrada = todo.get(device_id) or {}
        seq_ref['n'] = int(entrada.get('seq') or 0) + 1
        todo[device_id] = {'cmd': comando, 'seq': seq_ref['n']}
        return todo

    actualizar(_test_file(), {}, _encolar)
    return seq_ref['n']


# ==================== LA PLACA DEL PUESTO ====================

def _placa_del_puesto(puesto_id):
    """(device_id, ip) del lector RFID asignado a ese puesto, o (None, None).

    Lee el mismo registro que Admin -> Lectores RFID, para que asignar el
    lector a un puesto siga siendo el unico paso de configuracion.
    """
    from app.routes.sistema import _rfid_load_devices
    if not puesto_id:
        return None, None
    for device_id, dev in (_rfid_load_devices() or {}).items():
        if dev.get('puesto_id') == puesto_id:
            return device_id, (dev.get('ip') or '')
    return None, None


def _puesto_de_la_placa(device_id):
    from app.routes.sistema import _rfid_load_devices
    dev = (_rfid_load_devices() or {}).get(device_id) or {}
    return dev.get('puesto_id') or ''


# ==================== LOGICA DE LOS MICRO-INTERRUPTORES ====================
#
# Un MCP23017 trae 16 canales con pull-up interno: el que no tiene micro
# cableado flota en alto y la placa lo lee como "gaveta fuera" para siempre.
# En un puesto montado entero da igual (todos los canales llevan su micro),
# pero en banco -- o en un armario a medio cablear -- eso deja la placa
# creyendo que le han robado todas las gavetas.
#
# Por eso se puede ajustar por placa, desde Admin:
#   - 'invertir': el micro es normalmente abierto (NA) en vez de normalmente
#     cerrado (NC). Cambia la interpretacion del nivel de TODOS los canales.
#   - 'ignorar': canales sin cablear todavia. No cuentan como fuera, ni como
#     puestos, ni pueden disparar la alarma de gaveta robada.
#   - 'invertidos': canales CONCRETOS con la logica al reves del resto de la
#     placa. Nace de mezclar en un mismo expansor gavetas normales con
#     sensores de presencia de herramienta manual (dan GND cuando la
#     herramienta esta FUERA, la polaridad contraria a una gaveta): 'invertir'
#     no sirve para eso porque es global a los 16 canales.
#
# Se guarda en el MISMO registro de Admin -> Lectores RFID que ya lleva ip,
# fw y numero de gavetas, y viaja a la placa por el sondeo que ya existe
# (/api/esp32/rfid/gaveta/orden): ni tabla nueva ni canal nuevo. Los valores
# por defecto (False / lista vacia) son exactamente el comportamiento de
# siempre, asi que quitar la configuracion es volver atras del todo.

MICROS_CANAL_MAX = 128       # mismo tope que /test/led
MICROS_DEFECTO = {'invertir': False, 'ignorar': [], 'invertidos': [], 'bloques': []}


def _sanear_lista_canales(crudo):
    """Lista de canales 1..MICROS_CANAL_MAX, sin duplicados y ordenada."""
    canales = []
    for valor in (crudo or [])[:MICROS_CANAL_MAX]:
        try:
            canal = int(valor)
        except (TypeError, ValueError):
            continue
        if 1 <= canal <= MICROS_CANAL_MAX:
            canales.append(canal)
    return sorted(set(canales))


def _micros_cfg_normalizar(crudo):
    """Configuracion de micros saneada a partir de lo que venga (JSON o disco)."""
    crudo = crudo if isinstance(crudo, dict) else {}
    return {'invertir': bool(crudo.get('invertir')),
            'ignorar': _sanear_lista_canales(crudo.get('ignorar')),
            'invertidos': _sanear_lista_canales(crudo.get('invertidos')),
            'bloques': _sanear_bloques(crudo.get('bloques'))}


def _micros_cfg_device(device_id):
    """Configuracion de micros guardada para esa placa (la de siempre si no hay)."""
    if not device_id:
        return dict(MICROS_DEFECTO)
    from app.routes.sistema import _rfid_load_devices
    dev = (_rfid_load_devices() or {}).get(device_id) or {}
    return _micros_cfg_normalizar(dev.get('ptl_micros'))


# ==================== BLOQUES DE ENTRADAS (multiplexores) ====================
#
# Un bloque por MCP23017, de como mucho 16 LEDs. El bloque lo fija la
# direccion I2C: 0x20 = master, 0x21 = slave 1... (ver esp32/lib/gavetas.py).
# Cada bloque es la lista de entradas (1..16) en el orden de sus LEDs; las
# entradas que no salen estan deshabilitadas y no tienen LED, asi que los LEDs
# del bloque siguiente empiezan justo despues.
#
# Viaja DENTRO de la configuracion de micros ('bloques'), que ya va en cada
# sondeo y en cada empuje: una placa que se reinicia lo recupera sola. Lista
# vacia = sin bloques, la lectura de siempre (16 por expansor, en orden).
#
# Los terminales se asignan a numero de LED, que es la posicion en la tira:
# cambiar los bloques no mueve ninguna asignacion. Lo que si puede pasar es
# que un LED asignado cambie de bloque o de puesto dentro del bloque, o deje
# de existir; eso se avisa antes de guardar (ver _bloques_cambios).

BLOQUES_MAX = 8
ENTRADAS_POR_BLOQUE = 16
# Primera version del firmware que entiende 'bloques'. Una placa mas vieja
# lo ignora y sigue leyendo 16 por expansor: Admin lo avisa.
FW_BLOQUES = '2026-11-27a'


def _sanear_bloques(crudo):
    """[[entradas del master], [slave 1], ...] con entradas 1..16 sin repetir.

    Conserva el orden de cada bloque (es el orden de los LEDs) y quita los
    bloques vacios del final, que no aportan nada. Entrada 0 = LED sin sensor:
    el LED existe y conserva su numero, pero no se lee (puede repetirse).
    """
    if not isinstance(crudo, (list, tuple)):
        return []
    bloques = []
    for bloque in list(crudo)[:BLOQUES_MAX]:
        entradas = []
        for valor in (bloque if isinstance(bloque, (list, tuple)) else []):
            try:
                entrada = int(valor)
            except (TypeError, ValueError):
                continue
            if entrada == 0 or (1 <= entrada <= ENTRADAS_POR_BLOQUE and entrada not in entradas):
                entradas.append(entrada)
        bloques.append(entradas[:ENTRADAS_POR_BLOQUE])
    while bloques and not bloques[-1]:
        bloques.pop()
    return bloques


def _nombre_bloque(indice):
    return 'master' if indice == 0 else 'slave%d' % indice


def _posiciones_leds(bloques, total_sin_bloques):
    """{led: (bloque, puesto en el bloque, entrada)} segun esa configuracion.

    Sin bloques es la lectura de siempre: 16 por expansor, entrada n = LED n.
    """
    posiciones = {}
    if not bloques:
        for led in range(1, total_sin_bloques + 1):
            dentro = (led - 1) % ENTRADAS_POR_BLOQUE + 1
            posiciones[led] = ((led - 1) // ENTRADAS_POR_BLOQUE, dentro, dentro)
        return posiciones
    led = 0
    for indice, entradas in enumerate(bloques):
        for puesto, entrada in enumerate(entradas, start=1):
            led += 1
            posiciones[led] = (indice, puesto, entrada)
    return posiciones


def _total_gavetas(dev):
    """Gavetas de una placa: las de sus bloques, o las que ella dice tener."""
    bloques = _micros_cfg_normalizar((dev or {}).get('ptl_micros'))['bloques']
    if bloques:
        return sum(len(b) for b in bloques)
    return int((dev or {}).get('gavetas') or 0)


def _bloques_propuesta(dev, micros):
    """Bloques para empezar a editar una placa que aun no los tiene.

    Es como lee hoy: 16 entradas en orden por expansor. Los canales de
    'ignorar' (sin cablear) pasan a LED sin sensor (0): no se renumera nada.
    """
    total = int((dev or {}).get('gavetas') or 0)
    n_bloques = max(1, int((dev or {}).get('expansores') or 0),
                    (total + ENTRADAS_POR_BLOQUE - 1) // ENTRADAS_POR_BLOQUE)
    ignorar = set(micros['ignorar'])
    return [[0 if indice * ENTRADAS_POR_BLOQUE + entrada in ignorar else entrada
             for entrada in range(1, ENTRADAS_POR_BLOQUE + 1)]
            for indice in range(min(n_bloques, BLOQUES_MAX))]


def _invertidos_reubicar(invertidos, antes, despues, logica, invertir):
    """'invertidos' (por numero de LED) para la configuracion nueva de bloques.

    La polaridad es del micro, o sea de la entrada fisica: si los bloques
    mueven esa entrada a otro LED, la marca se va con ella; si la entrada se
    deshabilita, se pierde. Un LED que no existia antes se deja como estaba.

    'logica' es lo que se contesta en el modo aprender, por entrada:
    [{bloque, entrada, dentro}], con 'dentro' = lo que lee esa entrada (0/1)
    con la gaveta metida. Lo normal (sin invertir) es leer 0 dentro; el
    'invertir' general de la placa da la vuelta a eso, y 'invertidos' corrige
    solo los LEDs que no siguen la regla general.
    """
    por_entrada = {(b, e): led for led, (b, _p, e) in despues.items() if e}
    nuevos = set()
    for led in invertidos:
        posicion = antes.get(led)
        if posicion is None:
            nuevos.add(led)
            continue
        if not posicion[2]:
            continue    # LED sin sensor: no hay micro del que sea la marca
        destino = por_entrada.get((posicion[0], posicion[2]))
        if destino:
            nuevos.add(destino)
    for item in (logica if isinstance(logica, list) else []):
        if not isinstance(item, dict):
            continue
        try:
            clave = (int(item.get('bloque')), int(item.get('entrada')))
            dentro = int(item.get('dentro'))
        except (TypeError, ValueError):
            continue
        led = por_entrada.get(clave)
        if not led or dentro not in (0, 1):
            continue
        if (dentro == 1) != bool(invertir):
            nuevos.add(led)
        else:
            nuevos.discard(led)
    return _sanear_lista_canales(sorted(nuevos))


def _describir_posicion(posicion):
    if not posicion:
        return 'no existe'
    indice, puesto, entrada = posicion
    if not entrada:
        return '%s nº%d (sin sensor)' % (_nombre_bloque(indice), puesto)
    return '%s nº%d (entrada %d)' % (_nombre_bloque(indice), puesto, entrada)


def _bloques_cambios(puesto_id, antes, despues):
    """Terminales asignados cuyo LED cambia de bloque o de puesto, o desaparece.

    Que solo cambie la entrada de un LED (reordenar dentro del bloque) no se
    avisa: es justo lo que se esta arreglando, y la luz no se mueve.
    """
    if not puesto_id:
        return []
    cambios = []
    for canal, info in sorted(_canales_del_puesto(puesto_id).items()):
        viejo, nuevo = antes.get(canal), despues.get(canal)
        if nuevo and viejo and viejo[:2] == nuevo[:2]:
            continue
        if not nuevo and not viejo:
            continue    # ya no existia antes: no es cosa de este cambio
        cambios.append({'led': canal, 'terminal': info.get('terminal') or '',
                        'tipo': info.get('tipo') or 'terminal',
                        'antes': _describir_posicion(viejo),
                        'despues': _describir_posicion(nuevo),
                        'desaparece': not nuevo})
    return cambios


# ==================== LEDs FISICOS POR GAVETA ====================
#
# La mayoria de los puestos llevan 1 LED por gaveta (una tira WS2813, un pixel
# = un canal del MCP23017). El primer puesto piloto recablea a 3 LEDs por
# gaveta para que se vea mejor desde lejos; el resto se queda como esta. Es
# configurable por placa, igual que la logica de los micros: se guarda en el
# mismo registro de Admin -> Lectores RFID (ptl_leds_por_gaveta) y viaja en
# CADA sondeo (/api/esp32/rfid/gaveta/orden), no como un comando suelto, para
# que una placa que se reinicia lo recupere sola. El valor por defecto (1) es
# exactamente el comportamiento de siempre: multiplica los pixels de la tira,
# nunca el numero de gavetas/canales (eso sigue siendo n_gavetas / LED_GAVETA_MAX).

LEDS_POR_GAVETA_DEFECTO = 1
LEDS_POR_GAVETA_MAX = 16   # mismo tope que esp32/lib/gavetas.py:LEDS_POR_GAVETA_MAX


def _leds_por_gaveta_normalizar(crudo):
    """Numero de LEDs por gaveta saneado a partir de lo que venga (JSON o disco)."""
    try:
        n = int(crudo)
    except (TypeError, ValueError):
        return LEDS_POR_GAVETA_DEFECTO
    if not 1 <= n <= LEDS_POR_GAVETA_MAX:
        return LEDS_POR_GAVETA_DEFECTO
    return n


def _leds_por_gaveta_device(device_id):
    """LEDs por gaveta guardados para esa placa (1 si no hay nada configurado)."""
    if not device_id:
        return LEDS_POR_GAVETA_DEFECTO
    from app.routes.sistema import _rfid_load_devices
    dev = (_rfid_load_devices() or {}).get(device_id) or {}
    return _leds_por_gaveta_normalizar(dev.get('ptl_leds_por_gaveta'))


# ==================== BRILLO DE LOS LEDs (por color) ====================
#
# Los tres colores de la tira (objetivo, en_uso, error) van atenuados a
# proposito: un WS2813 a tope deslumbra a medio metro. El brillo de cada uno
# es ajustable por placa, igual que los micros y los LEDs por gaveta: se
# guarda en el MISMO registro de Admin -> Lectores RFID (ptl_brillo) y viaja
# en CADA sondeo (/api/esp32/rfid/gaveta/orden). BRILLO_MAX es un tope de
# seguridad bien por debajo de 255 para que nadie pueda subir el brillo hasta
# deslumbrar, y los valores por defecto coinciden EXACTAMENTE con los que ya
# llevaba el firmware: una placa o un servidor sin esta configuracion se
# comporta igual que siempre.

BRILLO_MAX = 200   # mismo tope que esp32/lib/gavetas.py:BRILLO_MAX
BRILLO_DEFECTO = {'objetivo': 70, 'en_uso': 90, 'error': 110}


def _brillo_cfg_normalizar(crudo):
    """Configuracion de brillo saneada a partir de lo que venga (JSON o disco)."""
    crudo = crudo if isinstance(crudo, dict) else {}
    cfg = {}
    for clave, defecto in BRILLO_DEFECTO.items():
        try:
            valor = int(crudo.get(clave))
        except (TypeError, ValueError):
            valor = defecto
        if not 0 <= valor <= BRILLO_MAX:
            valor = defecto
        cfg[clave] = valor
    return cfg


def _brillo_cfg_device(device_id):
    """Configuracion de brillo guardada para esa placa (la de siempre si no hay)."""
    if not device_id:
        return dict(BRILLO_DEFECTO)
    from app.routes.sistema import _rfid_load_devices
    dev = (_rfid_load_devices() or {}).get(device_id) or {}
    return _brillo_cfg_normalizar(dev.get('ptl_brillo'))


def _enviar_a_placa_con_datos(ip, payload, timeout=TIMEOUT_PLACA_PROBAR):
    """Como _enviar_a_placa pero devuelve también el JSON de la respuesta.

    Usado por los endpoints de prueba de cableado, donde la respuesta de la
    placa contiene los datos de los micros o el estado del LED.
    """
    if not ip:
        return False, 'El lector todavía no ha dicho su IP', {}
    cuerpo = json.dumps(payload).encode('utf-8')
    conexion = None
    try:
        conexion = http.client.HTTPConnection(ip, PUERTO_PLACA, timeout=timeout)
        conexion.request('POST', RUTA_PLACA, body=cuerpo,
                         headers={'Content-Type': 'application/json'})
        respuesta = conexion.getresponse()
        datos = respuesta.read(4096)
        if respuesta.status != 200:
            return False, 'La placa respondió %d' % respuesta.status, {}
        try:
            parsed = json.loads(datos.decode('utf-8'))
        except Exception:
            parsed = {}
        if parsed.get('ok') is False:
            return False, parsed.get('error') or 'La placa rechazó la orden', parsed
        return True, '', parsed
    except Exception as e:
        current_app.logger.info('pick-to-light test: la placa %s no responde: %s', ip, e)
        return False, 'La placa no responde (%s)' % type(e).__name__, {}
    finally:
        if conexion is not None:
            try:
                conexion.close()
            except Exception:
                pass


def _resolver_placa_test(datos):
    """Devuelve (device_id, ip) para un comando de prueba.

    Acepta device_id o puesto_id: durante pruebas de cableado el lector puede
    no estar asignado todavía a ningún puesto.
    """
    device_id = (datos.get('device_id') or '').strip().lower()[:64]
    if device_id:
        from app.routes.sistema import _rfid_load_devices
        dev = (_rfid_load_devices() or {}).get(device_id) or {}
        return device_id, dev.get('ip') or ''
    puesto_id = (datos.get('puesto_id') or '').strip()[:24]
    return _placa_del_puesto(puesto_id)


def _enviar_a_placa(ip, payload, timeout=TIMEOUT_PLACA):
    """POST corto al mini servidor de la placa. Devuelve (ok, motivo).

    Nunca lanza: un fallo de red aqui significa "sin luz", no "peticion rota".
    """
    if not ip:
        return False, 'El lector de este puesto todavia no ha dicho su IP'
    cuerpo = json.dumps(payload).encode('utf-8')
    conexion = None
    try:
        conexion = http.client.HTTPConnection(ip, PUERTO_PLACA, timeout=timeout)
        conexion.request('POST', RUTA_PLACA, body=cuerpo,
                         headers={'Content-Type': 'application/json'})
        respuesta = conexion.getresponse()
        datos = respuesta.read(2048)
        if respuesta.status != 200:
            return False, 'La placa respondio %d' % respuesta.status
        try:
            parsed = json.loads(datos.decode('utf-8'))
        except Exception:
            parsed = {}
        if parsed.get('ok') is False:
            return False, parsed.get('error') or 'La placa rechazo la orden'
        return True, ''
    except Exception as e:
        current_app.logger.info('pick-to-light: la placa %s no responde: %s', ip, e)
        return False, 'La placa de las gavetas no responde'
    finally:
        if conexion is not None:
            try:
                conexion.close()
            except Exception:
                pass


def _puesto_del_terminal(terminal):
    """Puesto al que pertenece un terminal, via su maquina.

    Sirve para que gestion de puestos pueda probar una gaveta sin tener que
    saberse el puesto: el terminal ya lo dice.
    """
    row = db.session.execute(text("""
        SELECT m.puesto_id
        FROM maquinas_terminales mt
        JOIN maquinas m ON m.id = mt.maquina_id
        WHERE mt.terminal_codigo = :codigo AND mt.activo = 1
        LIMIT 1
    """), {'codigo': terminal}).fetchone()
    return row[0] if row else ''



# ==================== CANALES PICK-TO-LIGHT (por puesto) ====================
#
# pick_to_light_canales sustituye a la vieja terminales_gavetas: una fila por
# (puesto, canal) en vez de por terminal solo, porque el LED 1 del puesto A y
# el LED 1 del puesto B son dos cajones fisicos completamente distintos (cada
# placa tiene su propia numeracion 1..N). 'activo' en vez de borrar de verdad
# conserva historico sin que el indice UNIQUE de fila activa lo bloquee.
#
# ESTA es la unica tabla desde la que se escribe la asignacion terminal ->
# gaveta -> LED -> RFID. La ficha de Terminales (app/routes/puestos.py) solo
# lee de aqui para mostrarla; no tiene ningun PUT/DELETE propio.
#
# 'tipo' ('terminal', el de siempre, o 'herramienta') reaprovecha toda esta
# tabla para la trazabilidad RFID de herramientas manuales: mismo canal,
# mismo RFID de gaveta, mismo kanban de doble caja, pero sin la validacion
# contra maquinas_terminales (una herramienta manual no esta atada a ninguna
# maquina). Ver asignar_canal().

def _canales_del_puesto(puesto_id):
    """{canal: {'terminal':..., 'gaveta':..., 'uid_rfid':..., 'uid_rfid_2':...,
    'tipo':...}} activos de este puesto. 'uid_rfid'/'uid_rfid_2' son las dos
    etiquetas del kanban de doble caja: cualquiera de las dos vale como valida
    para el canal. 'tipo' distingue un terminal de corte ('terminal', el de
    siempre) de una herramienta manual ('herramienta')."""
    if not puesto_id:
        return {}
    filas = db.session.execute(text("""
        SELECT canal, terminal_codigo, etiqueta_gaveta, uid_rfid, uid_rfid_2, tipo
        FROM pick_to_light_canales
        WHERE puesto_id = :puesto_id AND activo = 1
    """), {'puesto_id': puesto_id}).fetchall()
    return {fila[0]: {'terminal': fila[1], 'gaveta': fila[2],
                      'uid_rfid': fila[3], 'uid_rfid_2': fila[4],
                      'tipo': fila[5] or 'terminal'} for fila in filas}


def _gavetas_validas_del_puesto(puesto_id):
    """LEDs con un terminal de verdad detras, entre los de este puesto.

    Las herramientas manuales NO entran: una maquina cogida para trabajar esta
    fuera de su sitio todo el engaste y eso es lo normal, no una gaveta robada.
    Si entraran, la placa pondria la suya en rojo y pitaria al elegir terminal.

    Un expansor MCP23017 trae 16 canales aunque solo se haya cableado un
    microinterruptor: los que faltan quedan flotando con el pull-up interno y
    leen "abierto" todo el rato. Sin esta lista la placa los confundiria con
    gavetas robadas. Con ella, cualquier canal que no sea el numero de LED de
    algun terminal de este puesto es ruido del expansor y se ignora.
    """
    return sorted(canal for canal, info in _canales_del_puesto(puesto_id).items()
                  if info.get('tipo') != 'herramienta')


def _herramientas_del_puesto(puesto_id):
    """Canales de herramientas manuales que la placa debe vigilar en reposo."""
    return sorted(canal for canal, info in _canales_del_puesto(puesto_id).items()
                  if info.get('tipo') == 'herramienta')


def _info_uid(uid, puesto_id):
    """Dice a quien pertenece una etiqueta RFID leida, o None si no esta censada.

    Sirve para que, cuando el operario acerca una etiqueta que no toca, la
    pantalla pueda decirle QUE ha cogido y DONDE va, en vez de un generico
    "esa no es". 'en_este_puesto' distingue la gaveta de al lado de una
    herramienta que se ha ido a otro puesto.
    """
    if not uid:
        return None
    fila = db.session.execute(text("""
        SELECT c.puesto_id, c.canal, c.terminal_codigo, c.etiqueta_gaveta, c.tipo, p.nombre
        FROM pick_to_light_canales c
        LEFT JOIN puestos p ON p.id = c.puesto_id
        WHERE (c.uid_rfid = :uid OR c.uid_rfid_2 = :uid) AND c.activo = 1
    """), {'uid': uid}).fetchone()
    if not fila:
        return None
    return {'en_este_puesto': fila[0] == puesto_id, 'canal': fila[1],
            'nombre': fila[2], 'gaveta': fila[3] or fila[2],
            'tipo': fila[4] or 'terminal', 'puesto_nombre': fila[5] or fila[0]}


def _canal_del_terminal_en_puesto(terminal, puesto_id):
    """(canal, etiqueta_gaveta, uid_rfid, uid_rfid_2, tipo) del terminal EN ESE
    puesto, o (None, None, None, None, None). Las dos etiquetas de en medio
    son las de las dos cajas del kanban de doble caja: cualquiera de las dos
    vale. 'tipo' ('terminal'/'herramienta') va al final para no romper a quien
    ya desempaquetaba el tuple de 4 antes de que existiera.

    Buscar por (puesto, terminal) y no solo por terminal es lo que evita que
    un terminal con el mismo codigo asignado (por error) en dos puestos a la
    vez encienda la placa equivocada.
    """
    if not terminal or not puesto_id:
        return None, None, None, None, None
    row = db.session.execute(text("""
        SELECT canal, etiqueta_gaveta, uid_rfid, uid_rfid_2, tipo FROM pick_to_light_canales
        WHERE puesto_id = :puesto_id AND terminal_codigo = :terminal AND activo = 1
    """), {'puesto_id': puesto_id, 'terminal': terminal}).fetchone()
    if not row:
        return None, None, None, None, None
    return row[0], row[1], row[2], row[3], (row[4] or 'terminal')


def _maquina_del_terminal_en_puesto(terminal, puesto_id):
    """True si el terminal esta asignado a alguna maquina de ESE puesto."""
    row = db.session.execute(text("""
        SELECT 1 FROM maquinas_terminales mt
        JOIN maquinas m ON m.id = mt.maquina_id
        WHERE mt.terminal_codigo = :terminal AND mt.activo = 1 AND m.puesto_id = :puesto_id
        LIMIT 1
    """), {'terminal': terminal, 'puesto_id': puesto_id}).fetchone()
    return row is not None


def _normalizar_uid(bruto):
    """Mayusculas, sin espacios ni separadores: mismo formato en firmware,
    API y SQLite para que una comparacion de cadenas baste."""
    if not bruto:
        return ''
    return ''.join(str(bruto).split()).upper().replace(':', '').replace('-', '')


def _normalizar_caja(bruto):
    """1 o 2 (kanban de doble caja); por defecto 1 si no viene o es invalido,
    para que nada que ya llamara a estos endpoints sin 'caja' se rompa."""
    try:
        caja = int(bruto)
    except (TypeError, ValueError):
        return 1
    return 2 if caja == 2 else 1


def _columna_uid(caja):
    """Nombre de columna SQL para esa caja. Nunca se interpola texto de
    fuera: 'caja' ya viene saneado a 1 o 2 por _normalizar_caja."""
    return 'uid_rfid_2' if caja == 2 else 'uid_rfid'


def _ptl_invertidos_sincronizar(puesto_id, canal, es_herramienta):
    """Mete o saca 'canal' de la lista de 'invertidos' de la placa de ese
    puesto segun si el canal es ahora una herramienta manual o no.

    Un sensor de presencia de herramienta da GND cuando la herramienta esta
    FUERA (al reves que una gaveta de terminal), asi que sin esto habria que
    teclear a mano el numero de canal en Admin -> Lectores RFID cada vez que
    se asigna o se quita una herramienta. Solo toca ESTE canal: no pisa
    entradas de 'invertidos' que el admin haya metido a mano para otros
    canales por cualquier otro motivo.
    """
    device_id, ip = _placa_del_puesto(puesto_id)
    if not device_id:
        return

    cfg = _micros_cfg_device(device_id)
    invertidos = set(cfg['invertidos'])
    if es_herramienta:
        if canal in invertidos:
            return
        invertidos.add(canal)
    else:
        if canal not in invertidos:
            return
        invertidos.discard(canal)
    cfg['invertidos'] = _sanear_lista_canales(sorted(invertidos))

    from app.routes.sistema import _rfid_devices_actualizar

    def _guardar(devs):
        devs.setdefault(device_id, {})['ptl_micros'] = cfg
        return devs
    _rfid_devices_actualizar(_guardar)
    _enviar_a_placa(ip, {'micros_config': cfg})


def asignar_canal(puesto_id, canal, terminal, etiqueta, tipo='terminal'):
    """Valida y guarda una asignacion de canal. Devuelve (ok, error_o_None).

    Comparte esta funcion la API interactiva y la importacion masiva del
    kanban: las mismas reglas tienen que cumplirse vengan de donde vengan.

    'tipo' distingue un terminal de corte de verdad ('terminal', el de
    siempre) de una herramienta manual ('herramienta'): una herramienta no
    esta vinculada a ninguna maquina, asi que 'terminal' pasa a ser solo su
    nombre/codigo libre y se salta la validacion contra maquinas_terminales.
    Todo lo demas (canal unico por puesto, RFID de gaveta, kanban) es la
    misma infraestructura para los dos tipos.
    """
    from app.routes.puestos import LED_GAVETA_MAX
    tipo = 'herramienta' if tipo == 'herramienta' else 'terminal'
    if not puesto_id:
        return False, 'Falta el puesto'
    if not 1 <= canal <= LED_GAVETA_MAX:
        return False, 'El canal tiene que estar entre 1 y %d' % LED_GAVETA_MAX
    if not terminal:
        return False, 'Falta el terminal' if tipo == 'terminal' else 'Falta la herramienta'
    etiqueta = (etiqueta or '').strip()[:80]
    if not etiqueta:
        return False, 'La etiqueta de la gaveta no puede estar vacía'

    from app.routes.sistema import _rfid_load_devices
    device_id, _ = _placa_del_puesto(puesto_id)
    if device_id:
        dev = (_rfid_load_devices() or {}).get(device_id) or {}
        total = _total_gavetas(dev)
        if total and canal > total:
            return False, 'El canal %d no existe: esta placa solo tiene %d' % (canal, total)

    if tipo == 'terminal' and not _maquina_del_terminal_en_puesto(terminal, puesto_id):
        return False, ('El terminal %s no pertenece a ninguna máquina de este puesto' % terminal)

    ocupante_canal = db.session.execute(text("""
        SELECT terminal_codigo FROM pick_to_light_canales
        WHERE puesto_id = :puesto_id AND canal = :canal AND activo = 1
    """), {'puesto_id': puesto_id, 'canal': canal}).fetchone()
    if ocupante_canal and ocupante_canal[0] != terminal:
        return False, 'El canal %d ya lo usa el terminal %s en este puesto' % (canal, ocupante_canal[0])

    ocupante_terminal = db.session.execute(text("""
        SELECT canal FROM pick_to_light_canales
        WHERE puesto_id = :puesto_id AND terminal_codigo = :terminal AND activo = 1
    """), {'puesto_id': puesto_id, 'terminal': terminal}).fetchone()
    if ocupante_terminal and ocupante_terminal[0] != canal:
        return False, ('El terminal %s ya está en el canal %d de este puesto'
                       % (terminal, ocupante_terminal[0]))

    db.session.execute(text("""
        INSERT INTO pick_to_light_canales (puesto_id, canal, terminal_codigo, etiqueta_gaveta, tipo, activo)
        VALUES (:puesto_id, :canal, :terminal, :etiqueta, :tipo, 1)
        ON CONFLICT(puesto_id, canal) WHERE activo = 1 DO UPDATE
            SET terminal_codigo = excluded.terminal_codigo,
                etiqueta_gaveta = excluded.etiqueta_gaveta,
                tipo            = excluded.tipo,
                updated_at      = datetime('now')
    """), {'puesto_id': puesto_id, 'canal': canal, 'terminal': terminal,
           'etiqueta': etiqueta, 'tipo': tipo})
    db.session.commit()
    _ptl_invertidos_sincronizar(puesto_id, canal, tipo == 'herramienta')
    return True, None


def desasignar_canal(puesto_id, canal):
    """activo=0 en vez de borrar: conserva el historico de esa asignacion."""
    db.session.execute(text("""
        UPDATE pick_to_light_canales SET activo = 0, updated_at = datetime('now')
        WHERE puesto_id = :puesto_id AND canal = :canal AND activo = 1
    """), {'puesto_id': puesto_id, 'canal': canal})
    db.session.commit()
    _ptl_invertidos_sincronizar(puesto_id, canal, False)


@bp.route('/api/pick-to-light/canal', methods=['PUT'])
@requiere_pin_admin
def api_pick_to_light_asignar_canal():
    """Asigna o cambia el terminal de un canal fisico de un puesto.

    Unico sitio desde el que se escribe la asignacion terminal -> gaveta ->
    LED: la ficha de Terminales solo lee de aqui, nunca escribe.
    """
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        try:
            canal = int(datos.get('canal'))
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'El canal tiene que ser un número'}), 400
        terminal = (datos.get('terminal') or '').strip()[:40]
        etiqueta = (datos.get('etiqueta_gaveta') or '').strip()[:80]
        tipo = 'herramienta' if datos.get('tipo') == 'herramienta' else 'terminal'

        ok, error = asignar_canal(puesto_id, canal, terminal, etiqueta, tipo=tipo)
        if not ok:
            return jsonify({'success': False, 'message': error}), 400
        rfid_heredado, rfid_aviso = None, None
        if tipo == 'herramienta':
            from app.routes.maquinas_rfid import heredar_etiqueta_en_canal
            rfid_heredado, rfid_aviso = heredar_etiqueta_en_canal(puesto_id, canal, terminal)
        return jsonify({'success': True, 'puesto_id': puesto_id, 'canal': canal,
                        'terminal': terminal, 'etiqueta_gaveta': etiqueta, 'tipo': tipo,
                        'rfid_heredado': rfid_heredado, 'rfid_aviso': rfid_aviso})
    except Exception as e:
        return error_interno(e, 'Error al asignar el canal')


@bp.route('/api/pick-to-light/canal', methods=['DELETE'])
@requiere_pin_admin
def api_pick_to_light_desasignar_canal():
    try:
        puesto_id = (request.args.get('puesto_id') or '').strip()[:24]
        try:
            canal = int(request.args.get('canal'))
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'El canal tiene que ser un número'}), 400
        if not puesto_id:
            return jsonify({'success': False, 'message': 'Falta el puesto'}), 400

        desasignar_canal(puesto_id, canal)
        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e, 'Error al desasignar el canal')


# ==================== ALTA DE RFID POR CANAL (admin) ====================
#
# Las etiquetas RFID de gaveta se leen con el MISMO PN532 que ya usa el
# lector para el login de operarios: no hay hardware nuevo, hay que saber
# distinguir una lectura de la otra. La placa arma un "modo" (armado aqui, en
# el servidor) para la SIGUIENTE tarjeta que pase; mientras no este armado,
# el lector se comporta exactamente igual que siempre (login normal).
#
# El armado viaja por el mismo canal de comandos de prueba por sondeo
# (_test_encolar/_test_cargar) que ya usan test_led/test_micros: la placa lo
# recoge en su sondeo de /api/esp32/rfid/gaveta/orden (cada 750 ms) y activa
# el modo durante RFID_ARMADO_DURACION_MS. Un solo tiro: la propia placa lo
# desarma en cuanto lee una tarjeta, o solo si pasa el tiempo sin que nadie
# acerque nada.

RFID_ARMADO_DURACION_MS = 30_000   # "20-30 segundos" pedido: admin de pie delante del lector
# El modo de VERIFICACION (orden productiva) dura lo que un operario tarda en
# elegir el terminal, ir a por la gaveta y acercarla al lector: no puede ir
# por el canal de comandos de un solo tiro (_test_encolar), porque ESE mismo
# canal es el que usa /api/esp32/rfid/gaveta/orden para la orden de LED de
# cada puesto, y un comando ahi pendiente le roba el turno al 'led' normal en
# cuanto el sondeo lo ve (ver api_pick_to_light_orden). En vez de eso,
# 'rfid_modo' se calcula solo de lo que ya hay en el estado (uids_esperados +
# rfid_confirmado) y se manda en CADA sondeo junto al 'led': el propio
# lector_puesto.py lo va sincronizando solo, poll a poll, sin comandos sueltos
# que haya que acordarse de desarmar.


def _rfid_modo_de(actual):
    """rfid_modo que le toca mandar a la placa en el sondeo, o None."""
    if actual.get('uids_esperados') and not actual.get('rfid_confirmado'):
        return {'canal': actual.get('led'), 'orden_id': actual.get('orden_id')}
    return None


def _registrar_incidencia(puesto_id, canal, terminal, tipo, detalle=None):
    """Historial de incidencias de Pick-to-Light (RFID incorrecto/bypass/
    timeout, canal cruzado en la prueba guiada, micro sin respuesta...).

    Trazabilidad, no control de flujo: un fallo aqui nunca debe tumbar la
    peticion que lo origino.
    """
    try:
        db.session.execute(text("""
            INSERT INTO pick_to_light_incidencias (puesto_id, canal, terminal_codigo, tipo, detalle)
            VALUES (:puesto_id, :canal, :terminal, :tipo, :detalle)
        """), {'puesto_id': puesto_id, 'canal': canal, 'terminal': terminal,
              'tipo': tipo, 'detalle': detalle})
        db.session.commit()
    except Exception as e:
        current_app.logger.warning('No se pudo registrar incidencia PTL (%s): %s', tipo, e)


def _rfid_armado_file():
    base = current_app.config.get('DATA_DIR') or os.path.join(
        os.path.dirname(current_app.root_path), 'data')
    return os.path.join(base, 'pick_to_light_rfid_armado.json')


def _rfid_armado_cargar():
    return cargar(_rfid_armado_file(), {})


def _rfid_armado_guardar(datos):
    guardar(_rfid_armado_file(), datos)


def _rfid_ocupante(uid, excluir_puesto=None, excluir_canal=None):
    """(puesto_id, canal, terminal) donde ya esta activo este UID, o None.

    Comprueba las DOS columnas (uid_rfid y uid_rfid_2, caja 1 y caja 2 del
    kanban de doble caja): un UID no puede repetirse ni entre canales
    distintos ni entre las dos cajas de un mismo canal ni de canales
    distintos. 'excluir_*' deja pasar la fila que se esta editando (cambiar
    la etiqueta de la MISMA gaveta no puede chocar consigo misma).
    """
    fila = db.session.execute(text("""
        SELECT puesto_id, canal, terminal_codigo FROM pick_to_light_canales
        WHERE (uid_rfid = :uid OR uid_rfid_2 = :uid) AND activo = 1
    """), {'uid': uid}).fetchone()
    if not fila:
        return None
    if fila[0] == excluir_puesto and fila[1] == excluir_canal:
        return None
    return fila


@bp.route('/api/pick-to-light/canal/rfid/armar', methods=['POST'])
@requiere_pin_admin
def api_pick_to_light_rfid_armar():
    """Deja el lector del puesto a la espera de la PRÓXIMA tarjeta leída.

    No hace falta que el canal tenga ya un terminal asignado: se puede armar
    para identificar una etiqueta antes de decidir a qué gaveta va, aunque el
    flujo normal (Admin) primero asigna terminal y luego arma el RFID.
    """
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        try:
            canal = int(datos.get('canal'))
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'El canal tiene que ser un número'}), 400
        caja = _normalizar_caja(datos.get('caja'))

        device_id, _ = _placa_del_puesto(puesto_id)
        if not device_id:
            return jsonify({'success': False, 'message': 'Este puesto no tiene lector asignado'}), 404

        seq = _test_encolar(device_id, {
            'ptl_rfid_modo': 'alta', 'canal': canal,
            'duracion_ms': RFID_ARMADO_DURACION_MS,
        })
        armado = _rfid_armado_cargar()
        armado[device_id] = {'puesto_id': puesto_id, 'canal': canal, 'caja': caja,
                             'seq': seq, 'uid': None, 'listo': False}
        _rfid_armado_guardar(armado)

        return jsonify({'success': True, 'device_id': device_id, 'seq': seq,
                        'segundos': RFID_ARMADO_DURACION_MS // 1000})
    except Exception as e:
        return error_interno(e, 'Error al armar la lectura RFID')


@bp.route('/api/pick-to-light/canal/rfid/armar', methods=['GET'])
@requiere_pin_admin
def api_pick_to_light_rfid_sondear():
    """Lo que sondea el panel de admin mientras espera a que se acerque la gaveta."""
    try:
        device_id = (request.args.get('device_id') or '').strip().lower()[:64]
        try:
            seq = int(request.args.get('seq') or 0)
        except (TypeError, ValueError):
            seq = 0
        entrada = (_rfid_armado_cargar().get(device_id) or {})
        listo = bool(seq and int(entrada.get('seq') or 0) == seq and entrada.get('listo'))
        return jsonify({'success': True, 'listo': listo,
                        'uid': entrada.get('uid') if listo else None})
    except Exception as e:
        return error_interno(e, 'Error al consultar la lectura RFID')


@bp.route('/api/pick-to-light/canal/rfid', methods=['PUT'])
@requiere_pin_admin
def api_pick_to_light_rfid_confirmar():
    """Confirma y guarda el UID leído para un canal que YA tiene terminal.

    'caja' (1 o 2, por defecto 1) decide si se guarda en uid_rfid o
    uid_rfid_2: las dos etiquetas del kanban de doble caja para este canal.
    """
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        try:
            canal = int(datos.get('canal'))
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'El canal tiene que ser un número'}), 400
        uid = _normalizar_uid(datos.get('uid'))
        if not uid:
            return jsonify({'success': False, 'message': 'Falta el UID leído'}), 400
        caja = _normalizar_caja(datos.get('caja'))
        columna = _columna_uid(caja)

        fila = db.session.execute(text("""
            SELECT terminal_codigo FROM pick_to_light_canales
            WHERE puesto_id = :puesto_id AND canal = :canal AND activo = 1
        """), {'puesto_id': puesto_id, 'canal': canal}).fetchone()
        if not fila:
            return jsonify({'success': False,
                            'message': 'Asigna primero un terminal a este canal'}), 400

        choque = _rfid_ocupante(uid, excluir_puesto=puesto_id, excluir_canal=canal)
        if choque:
            return jsonify({'success': False,
                            'message': ('Este UID ya está asignado al canal %d (terminal %s) '
                                       'de otro puesto' % (choque[1], choque[2]))
                                       if choque[0] != puesto_id else
                                       ('Este UID ya está asignado al canal %d (terminal %s) '
                                       'de este mismo puesto' % (choque[1], choque[2]))}), 409

        db.session.execute(text("""
            UPDATE pick_to_light_canales SET %s = :uid, updated_at = datetime('now')
            WHERE puesto_id = :puesto_id AND canal = :canal AND activo = 1
        """ % columna), {'uid': uid, 'puesto_id': puesto_id, 'canal': canal})
        db.session.commit()

        # La etiqueta de una herramienta sube a su máquina si esta no tiene
        # (maquinas_rfid.py). Ya está guardada en el canal: si esto falla, se avisa
        # en el log y el canal se queda como está.
        maquina = None
        if caja == 1:
            try:
                from app.routes.maquinas_rfid import subir_etiqueta_del_canal
                maquina = subir_etiqueta_del_canal(puesto_id, canal)
            except Exception:
                current_app.logger.exception('No se pudo pasar la etiqueta del canal a su máquina')
        return jsonify({'success': True, 'uid': uid, 'caja': caja, 'maquina_heredada': maquina})
    except Exception as e:
        return error_interno(e, 'Error al guardar el RFID del canal')


@bp.route('/api/pick-to-light/canal/rfid', methods=['DELETE'])
@requiere_pin_admin
def api_pick_to_light_rfid_desvincular():
    """Desvincula el UID de una caja del canal. 'caja' en query args (1 o 2,
    por defecto 1) decide que columna se pone a NULL."""
    try:
        puesto_id = (request.args.get('puesto_id') or '').strip()[:24]
        try:
            canal = int(request.args.get('canal'))
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'El canal tiene que ser un número'}), 400
        columna = _columna_uid(_normalizar_caja(request.args.get('caja')))

        db.session.execute(text("""
            UPDATE pick_to_light_canales SET %s = NULL, updated_at = datetime('now')
            WHERE puesto_id = :puesto_id AND canal = :canal AND activo = 1
        """ % columna), {'puesto_id': puesto_id, 'canal': canal})
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e, 'Error al desvincular el RFID')


@bp.route('/api/esp32/rfid/gaveta/lectura', methods=['POST'])
def api_esp32_rfid_gaveta_lectura():
    """La placa manda una lectura RFID de GAVETA (alta o verificación).

    Nunca se confunde con el login de operarios: solo llega aquí cuando el
    servidor había armado el modo (ver /canal/rfid/armar) y la placa lo
    desarma sola tras una lectura, así que esto nunca compite con
    /api/esp32/rfid/entrada.
    """
    try:
        from app.routes.sistema import _esp32_device_id
        datos = request.get_json(silent=True) or {}
        device_id = _esp32_device_id(datos.get('device_id'))
        if not device_id:
            return jsonify({'success': False, 'message': 'Falta device_id'}), 400

        uid = _normalizar_uid(datos.get('uid'))
        tipo = (datos.get('tipo') or '').strip()[:20]
        if not uid:
            return jsonify({'success': False, 'ok': False, 'mensaje': 'Lectura vacía'}), 400

        if tipo == 'alta':
            armado = _rfid_armado_cargar()
            entrada = armado.get(device_id)
            if not entrada:
                # Se desarmo (caducidad/otra prueba) antes de que llegara la lectura.
                return jsonify({'success': True, 'ok': False,
                                'mensaje': 'La lectura llegó tarde, vuelve a pulsar "Asignar RFID"'})
            choque = _rfid_ocupante(uid, excluir_puesto=entrada.get('puesto_id'),
                                    excluir_canal=entrada.get('canal'))
            entrada['uid'] = uid
            entrada['listo'] = True
            armado[device_id] = entrada
            _rfid_armado_guardar(armado)
            if choque:
                return jsonify({'success': True, 'ok': False,
                                'mensaje': 'Esa etiqueta ya está en uso en otra gaveta'})
            return jsonify({'success': True, 'ok': True, 'mensaje': 'Leído: %s' % uid})

        if tipo == 'verificar':
            orden_id = (datos.get('orden_id') or '').strip()
            puesto_id = _puesto_de_la_placa(device_id)
            if not puesto_id:
                return jsonify({'success': True, 'ok': False, 'mensaje': 'Lector sin puesto'})

            actual = _estado_cargar().get(puesto_id) or {}
            # Del lector de OTRO puesto no puede llegar (device_id ya resuelve
            # el puesto), y una orden vieja (id distinto, o ya sin objetivo)
            # no puede confirmar la de ahora: por eso manda el orden_id, no
            # basta con que el puesto coincida.
            if not actual.get('led') or not orden_id or actual.get('orden_id') != orden_id:
                return jsonify({'success': True, 'ok': False,
                                'mensaje': 'Esta lectura ya no corresponde a ningún trabajo activo'})

            uids_esperados = actual.get('uids_esperados') or []
            if not uids_esperados:
                return jsonify({'success': True, 'ok': False, 'mensaje': 'Esta gaveta no lleva RFID'})

            # Cualquiera de las dos etiquetas del kanban de doble caja vale.
            correcto = uid in uids_esperados

            def _marcar(estado):
                act = estado.get(puesto_id) or {}
                # Revalida bajo el candado: entre la lectura de arriba y aqui
                # la orden puede haber cambiado.
                if not act.get('led') or act.get('orden_id') != orden_id:
                    return estado
                if correcto:
                    act['rfid_confirmado'] = True
                    act['uid_incorrecto'] = None
                else:
                    act['uid_incorrecto'] = uid
                estado[puesto_id] = act
                return estado

            _estado_actualizar(_marcar)

            if not correcto:
                _registrar_incidencia(puesto_id, actual.get('led'), actual.get('terminal'),
                                      'rfid_incorrecto', 'esperado=%s leido=%s' % (
                                          '/'.join(uids_esperados), uid))
                return jsonify({'success': True, 'ok': False,
                                'mensaje': 'La etiqueta leída no corresponde a la gaveta esperada'})
            # UID correcto: se guarda como validado aunque el micro correcto
            # aun no se haya abierto (puede llegar antes); la confirmacion
            # final la decide _calcular_estado_orden con las dos cosas.
            return jsonify({'success': True, 'ok': True, 'mensaje': 'Gaveta verificada'})

        return jsonify({'success': True, 'ok': False, 'mensaje': 'Modo no soportado'}), 400
    except Exception as e:
        return error_interno(e, 'Error al procesar la lectura RFID')


def _backend_pythonanywhere():
    """True si el servidor no puede abrir conexiones a las IP privadas."""
    host = (request.host or '').split(':', 1)[0].lower()
    return host.endswith('.pythonanywhere.com')


def _parsear_intrusas(crudo):
    """'3,5' -> [3, 5]. Lista de gavetas abiertas que no tocaban."""
    numeros = []
    for trozo in (crudo or '').split(',')[:64]:
        trozo = trozo.strip()
        if not trozo:
            continue
        try:
            numeros.append(int(trozo))
        except ValueError:
            continue
    return sorted(set(numeros))


def _atencion_marcar(puesto_id):
    """Apunta que hay un operario atendiendo ese puesto ahora mismo."""
    if not puesto_id:
        return

    def _set(estado):
        estado.setdefault(puesto_id, {})['atencion_hasta'] = time.time() + ATENCION_S
        return estado
    _estado_actualizar(_set)


def _atencion_viva(puesto_id):
    """True si el puesto tuvo un aviso de atencion hace menos de ATENCION_S."""
    if not puesto_id:
        return False
    try:
        actual = _estado_cargar().get(puesto_id) or {}
        return float(actual.get('atencion_hasta') or 0) > time.time()
    except (TypeError, ValueError):
        return False


def _placa_en_contacto(device_id):
    """True si esa placa ha dado señales de vida hace poco (ver last_seen).

    Sirve para distinguir "la placa aún no ha contestado" de "aquí no hay
    placa": lo primero merece esperar la luz unos segundos, lo segundo no, y
    confundirlos saca un modal de gaveta en un puesto con el lector desenchufado.
    """
    if not device_id:
        return False
    try:
        from app.routes.sistema import _rfid_load_devices
        dev = (_rfid_load_devices() or {}).get(device_id) or {}
        visto = datetime.fromisoformat(dev.get('last_seen', ''))
        return (datetime.now() - visto).total_seconds() < MARGEN_PLACA_VIVA_S
    except Exception:
        return False


def _esperar_confirmacion_luz(puesto_id, led):
    """Espera acotada a que la placa confirme por sondeo que ENCENDIÓ 'led'.

    Solo tiene sentido en el camino PAW (ver _backend_pythonanywhere): ahí no
    hay forma de saber si la luz se encendió de verdad salvo esperando a que
    la propia placa lo diga en su próximo GET a /api/esp32/rfid/gaveta/orden
    (cada 750 ms). No bloquea de más: TIMEOUT_PLACA_PROBAR ya deja precedente
    de esperas bloqueantes similares en este mismo fichero.
    """
    transcurrido = 0.0
    while transcurrido < ESPERA_CONFIRMACION_PAW_S:
        actual = _estado_cargar().get(puesto_id) or {}
        if actual.get('led') == led and actual.get('placa_confirmo_luz'):
            return True
        time.sleep(PAUSA_CONFIRMACION_PAW_S)
        transcurrido += PAUSA_CONFIRMACION_PAW_S
    actual = _estado_cargar().get(puesto_id) or {}
    return actual.get('led') == led and bool(actual.get('placa_confirmo_luz'))


# ==================== API PARA LA APP ====================

@bp.route('/api/pick-to-light/encender', methods=['POST'])
def api_pick_to_light_encender():
    """Enciende la gaveta del terminal elegido en el puesto indicado.

    Responde SIEMPRE 200. 'activo' dice si hay luz de verdad; cuando es False,
    'motivo' explica por que, para poder enseñarlo sin dejar a nadie parado.
    """
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        terminal = (datos.get('terminal') or '').strip()[:40]

        if not puesto_id or not terminal:
            return jsonify({'success': True, 'activo': False,
                            'motivo': 'Falta el puesto o el terminal'})

        led, gaveta, uid_rfid, uid_rfid_2, tipo = _canal_del_terminal_en_puesto(terminal, puesto_id)
        if not led:
            return jsonify({'success': True, 'activo': False, 'gaveta': gaveta,
                            'motivo': 'El terminal %s no tiene gaveta con luz en este puesto' % terminal})

        # La herramienta con etiqueta en su máquina se comprueba aparte, con o sin
        # PTL (v3-maquina-rfid.js): aquí solo la luz. Si la placa quedara en modo
        # verificar, se quedaría con la lectura y habría que pasarla dos veces.
        if tipo == 'herramienta' and datos.get('rfid_aparte'):
            uid_rfid = uid_rfid_2 = None

        device_id, ip = _placa_del_puesto(puesto_id)
        if not device_id:
            return jsonify({'success': True, 'activo': False, 'gaveta': gaveta, 'led': led,
                            'motivo': 'Este puesto no tiene lector asignado en Admin'})

        validas = _gavetas_validas_del_puesto(puesto_id)
        # 'fijo' (verde que se queda quieto: "este es el tuyo, aun no hace falta
        # cogerlo") o 'parpadeo' (verde intermitente: "cogelo ya"). Se pasa de
        # uno a otro sin nueva orden con /destellar.
        parpadeo = datos.get('modo') == 'parpadeo'
        payload = {'led': led, 'terminal': terminal, 'validas': validas}
        if parpadeo:
            payload['parpadeo'] = True
        ok, motivo = _enviar_a_placa(ip, payload)

        # Cada encendido es una orden nueva: el orden_id es lo que evita que
        # una lectura RFID tardia de la orden ANTERIOR (p.ej. el operario tapa
        # la etiqueta ya con el terminal siguiente elegido) confirme algo que
        # no toca. Si esta gaveta lleva RFID, /orden ira mandando el modo de
        # verificacion en cada sondeo mientras 'rfid_confirmado' siga a False
        # (ver _rfid_modo_de); si no lleva, no se manda nada.
        orden_id = uuid.uuid4().hex[:12]

        # Se apunta la peticion aunque la placa no conteste: asi el sondeo del
        # navegador sabe que ya no espera nada de un terminal anterior.
        def _set(estado):
            # La marca de atencion sobrevive al encendido: si no, al terminar
            # este terminal el puesto volveria al sondeo lento con el operario
            # todavia delante, eligiendo el siguiente.
            atencion = (estado.get(puesto_id) or {}).get('atencion_hasta')
            # La herramienta de la maquina (azul en uso) no es parte de la
            # orden: sobrevive a que se encienda otra gaveta.
            herramienta = (estado.get(puesto_id) or {}).get('herramienta')
            estado[puesto_id] = {'atencion_hasta': atencion, 'herramienta': herramienta,
                                 'led': led, 'terminal': terminal, 'gaveta': gaveta,
                                 'recogida': False, 'devuelta': False, 'validas': validas,
                                 'parpadeo': parpadeo, 'tipo': tipo,
                                 'error_led': None, 'intrusas': [], 'eventos': [],
                                 'orden_id': orden_id,
                                 'uids_esperados': [u for u in (uid_rfid, uid_rfid_2) if u],
                                 'rfid_confirmado': False, 'uid_incorrecto': None,
                                 'placa_confirmo_luz': False}
            return estado
        _estado_actualizar(_set)

        remoto = not ok and _backend_pythonanywhere()
        activo = ok
        motivo_final = motivo
        if remoto:
            # No se puede asumir que la luz se encendio solo porque no se
            # pudo empujar la orden: hay que esperar a que la propia placa lo
            # confirme por su sondeo (ver api_pick_to_light_orden).
            confirmado = _esperar_confirmacion_luz(puesto_id, led)
            activo = confirmado
            motivo_final = ('' if confirmado else
                            'La placa no confirmó la luz a tiempo (PAW)')

        # 'pendiente': no hay confirmación TODAVÍA, pero la placa está viva y la
        # orden ya está apuntada, así que lo normal es que la luz se encienda en
        # cuanto la placa sondee. Sin esto, una placa en reposo (4 s entre
        # sondeos) llegaba siempre tarde a la espera de arriba y el navegador se
        # saltaba la puerta de confirmación: la gaveta se encendía sola con el
        # operario ya en la lista de paquetes.
        pendiente = (not activo) and _placa_en_contacto(device_id)
        if pendiente:
            motivo_final = ''
        return jsonify({'success': True, 'activo': activo, 'pendiente': pendiente,
                'led': led, 'gaveta': gaveta, 'tipo': tipo,
                'rfid': bool(uid_rfid or uid_rfid_2), 'motivo': motivo_final})
    except Exception as e:
        return error_interno(e, 'Error al encender la gaveta')


@bp.route('/api/pick-to-light/apagar', methods=['POST'])
def api_pick_to_light_apagar():
    """Apaga todas las luces del puesto (terminal terminado o cambiado)."""
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        if not puesto_id:
            return jsonify({'success': True, 'activo': False, 'motivo': 'Falta el puesto'})

        device_id, ip = _placa_del_puesto(puesto_id)
        ok = False
        if device_id:
            ok, _ = _enviar_a_placa(ip, {'apagar': True})

        def _borrar(estado):
            # Se va la orden, pero NO la atencion: el operario que acaba de
            # terminar un terminal sigue delante eligiendo el siguiente, y la
            # placa tiene que seguir rapida para que esa gaveta encienda ya.
            # Para todo lo demas un puesto con solo esta marca se lee igual
            # que uno que no esta: el resto de campos se consultan con .get.
            estado[puesto_id] = {'atencion_hasta': time.time() + ATENCION_S,
                                 'herramienta': (estado.get(puesto_id) or {}).get('herramienta')}
            return estado
        _estado_actualizar(_borrar)

        return jsonify({'success': True, 'activo': ok})
    except Exception as e:
        return error_interno(e, 'Error al apagar las gavetas')


@bp.route('/api/pick-to-light/destellar', methods=['POST'])
def api_pick_to_light_destellar():
    """Pasa la gaveta encendida de verde fijo a verde parpadeando.

    Engastado enciende la gaveta del terminal en cuanto se elige (fija), y la
    hace parpadear cuando se elige el carro: ahi es cuando hay que cogerla.
    Es un cambio sobre la orden en curso, no una orden nueva: no toca la
    recogida ni la verificacion RFID.

    Responde SIEMPRE 200, y sin orden activa no hace nada.
    """
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        if not puesto_id:
            return jsonify({'success': True, 'activo': False})

        def _set(estado):
            actual = estado.get(puesto_id) or {}
            if actual.get('led'):
                actual['parpadeo'] = True
                estado[puesto_id] = actual
            return estado
        estado = _estado_actualizar(_set)

        if (estado.get(puesto_id) or {}).get('led'):
            _device_id, ip = _placa_del_puesto(puesto_id)
            if ip:
                _enviar_a_placa(ip, {'parpadeo': True})
        return jsonify({'success': True, 'activo': bool((estado.get(puesto_id) or {}).get('led'))})
    except Exception as e:
        return error_interno(e, 'Error al hacer parpadear la gaveta')


# ==================== HERRAMIENTA DE LA MAQUINA ====================
#
# La herramienta de la maquina elegida es una segunda luz, independiente de la
# orden (la gaveta del terminal): azul fijo mientras se trabaja con ella, aunque
# se cambie de terminal, y azul parpadeando cuando toca devolverla (acaba la
# maquina, se cambia de maquina/puesto, se cierra sesion o se recarga la pagina)
# hasta que su micro dice que ha vuelto. Vive en estado[puesto]['herramienta'] =
# {'led', 'terminal', 'modo': 'en_uso'|'devolver'}; sin ella no hay luz.

def _herramienta_devuelta(estado, puesto_id):
    """Quita la herramienta del estado si se estaba esperando su devolucion."""
    actual = estado.get(puesto_id) or {}
    herr = actual.get('herramienta')
    if herr and herr.get('modo') == 'devolver':
        actual['herramienta'] = None
        estado[puesto_id] = actual
    return estado


def _cerrar_si_devuelta(estado, puesto_id):
    """Tras un cierre de sesion, la orden se borra en cuanto devuelven la gaveta.

    La orden se queda viva mientras falte la gaveta para que la placa siga
    pidiendola (azul parpadeando, pitido, display); al volver, verde un
    momento y fuera. La herramienta de la maquina y la atencion se conservan.
    """
    actual = estado.get(puesto_id) or {}
    if actual.get('cerrar_al_devolver') and actual.get('devuelta'):
        estado[puesto_id] = {'atencion_hasta': actual.get('atencion_hasta'),
                             'herramienta': actual.get('herramienta')}
    return estado


@bp.route('/api/pick-to-light/cierre', methods=['POST'])
def api_pick_to_light_cierre():
    """El operario se va a mitad de trabajo (cierra sesion, cambia de maquina o
    de puesto, cierra o recarga la pestana): hay que comprobar lo que falta.

    - Gaveta de terminal sacada: sigue pidiendo devolverla (azul parpadeando,
      pitido y mensaje en el display) hasta que vuelva; entonces se borra.
    - Herramienta de la maquina: igual, a devolver.
    - Gaveta encendida pero sin sacar: se apaga, no hay nada que devolver.

    Tambien lo manda un sendBeacon (JSON sin Content-Type). Responde SIEMPRE
    200 y sin luz no hace nada.
    """
    try:
        datos = request.get_json(force=True, silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        resultado = {'gaveta': False, 'herramienta': None, 'apagar': False}

        def _set(estado):
            actual = estado.get(puesto_id) or {}
            herr = actual.get('herramienta')
            if actual.get('led'):
                fuera = bool(actual.get('recogida')) and not actual.get('devuelta')
                if actual.get('tipo') == 'herramienta':
                    # Se iba a mitad de coger la herramienta de la maquina:
                    # si ya la tiene en la mano, pasa a ser "a devolver".
                    if fuera:
                        herr = {'led': actual['led'], 'modo': 'en_uso',
                                'terminal': actual.get('terminal'),
                                'gaveta': actual.get('gaveta')}
                    actual = {'atencion_hasta': actual.get('atencion_hasta'),
                              'herramienta': herr}
                    resultado['apagar'] = True
                elif fuera:
                    actual['esperando_devolucion'] = True
                    actual['cerrar_al_devolver'] = True
                    resultado['gaveta'] = True
                else:
                    actual = {'atencion_hasta': actual.get('atencion_hasta'),
                              'herramienta': herr}
                    resultado['apagar'] = True
            if herr:
                herr['modo'] = 'devolver'
                actual['herramienta'] = herr
                resultado['herramienta'] = dict(herr)
            if actual or herr:
                estado[puesto_id] = actual
            return estado

        if puesto_id:
            _estado_actualizar(_set)
            if resultado['gaveta'] or resultado['herramienta']:
                _atencion_marcar(puesto_id)
            _device_id, ip = _placa_del_puesto(puesto_id)
            if ip:
                if resultado['apagar']:
                    _enviar_a_placa(ip, {'apagar': True})
                if resultado['herramienta']:
                    _enviar_a_placa(ip, {'herramienta': {
                        'led': resultado['herramienta']['led'], 'modo': 'devolver'}})
        return jsonify({'success': True, 'gaveta': resultado['gaveta'],
                        'herramienta': bool(resultado['herramienta'])})
    except Exception as e:
        return error_interno(e, 'Error al cerrar el pick-to-light')


@bp.route('/api/pick-to-light/herramienta/en-uso', methods=['POST'])
def api_pick_to_light_herramienta_en_uso():
    """La herramienta de la orden en curso pasa a 'en uso' (azul fijo).

    Se llama tras confirmar la herramienta de la maquina. Si la orden en curso
    no es una herramienta (o no hay luz), no hace nada. Responde SIEMPRE 200.
    """
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        resultado = {}

        def _set(estado):
            actual = estado.get(puesto_id) or {}
            if actual.get('led') and actual.get('tipo') == 'herramienta':
                actual['herramienta'] = {'led': actual['led'], 'modo': 'en_uso',
                                         'terminal': actual.get('terminal'),
                                         'gaveta': actual.get('gaveta')}
                estado[puesto_id] = actual
                resultado.update(actual['herramienta'])
            return estado
        if puesto_id:
            _estado_actualizar(_set)
        if resultado:
            _device_id, ip = _placa_del_puesto(puesto_id)
            if ip:
                _enviar_a_placa(ip, {'herramienta': {'led': resultado['led'], 'modo': 'en_uso'}})
        return jsonify({'success': True, 'activo': bool(resultado)})
    except Exception as e:
        return error_interno(e, 'Error al marcar la herramienta en uso')


@bp.route('/api/pick-to-light/herramienta/devolver', methods=['POST'])
def api_pick_to_light_herramienta_devolver():
    """Pide devolver la herramienta: su luz pasa a azul parpadeando.

    Tambien lo manda un sendBeacon al cerrar o recargar la pestana, asi que
    acepta el JSON sin Content-Type. Sin herramienta en uso no hace nada.
    """
    try:
        datos = request.get_json(force=True, silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        resultado = {}

        def _set(estado):
            actual = estado.get(puesto_id) or {}
            herr = actual.get('herramienta')
            if herr:
                herr['modo'] = 'devolver'
                actual['herramienta'] = herr
                estado[puesto_id] = actual
                resultado.update(herr)
            return estado
        if puesto_id:
            _estado_actualizar(_set)
            if resultado:
                # La placa tiene que enterarse rapido: sondeo rapido y empuje.
                _atencion_marcar(puesto_id)
                _device_id, ip = _placa_del_puesto(puesto_id)
                if ip:
                    _enviar_a_placa(ip, {'herramienta': {'led': resultado['led'],
                                                         'modo': 'devolver'}})
        return jsonify({'success': True, 'activo': bool(resultado)})
    except Exception as e:
        return error_interno(e, 'Error al pedir la devolución de la herramienta')


@bp.route('/api/pick-to-light/devolucion/iniciar', methods=['POST'])
def api_pick_to_light_devolucion_iniciar():
    """Avisa a la placa de que toca devolver la gaveta ya.

    Lo llama la pantalla de engastado (esperarDevolucionGaveta en
    v3-gavetas.js) en cuanto el operario termina el terminal en curso, no
    Admin -- mismo criterio que /atencion y /incidencia, sin
    @requiere_pin_admin. El LED del objetivo pasa de azul fijo a parpadear
    en azul hasta que lo devuelvan, momento en el que la propia placa lo
    confirma en verde (ver marcar_espera_devolucion en esp32/lib/gavetas.py).

    Responde SIEMPRE 200: esto no puede bloquear al operario por una luz.
    Si el puesto no existe o no hay orden activa, no hace nada.
    """
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        if not puesto_id:
            return jsonify({'success': True})

        def _set(estado):
            actual = estado.get(puesto_id) or {}
            if actual.get('led'):
                actual['esperando_devolucion'] = True
                estado[puesto_id] = actual
            return estado
        _estado_actualizar(_set)

        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e, 'Error al avisar de la devolución de la gaveta')


def _calcular_estado_orden(actual):
    """Estado de la orden en curso, calculado a partir de lo ya guardado
    (no se persiste aparte, para no tener dos fuentes de verdad).

    pendiente | esperando_micro | esperando_rfid | confirmada | rfid_incorrecto
    """
    if not actual.get('led'):
        return 'pendiente'
    if actual.get('uid_incorrecto'):
        return 'rfid_incorrecto'
    if not actual.get('recogida'):
        return 'esperando_micro'
    if actual.get('uids_esperados') and not actual.get('rfid_confirmado'):
        return 'esperando_rfid'
    return 'confirmada'


@bp.route('/api/pick-to-light/atencion', methods=['POST'])
def api_pick_to_light_atencion():
    """Avisa de que hay un operario a punto de elegir terminal en ese puesto.

    Lo manda la pantalla de engastado al enseñar la lista de terminales, unos
    segundos antes de que el operario elija. Con eso la placa ya esta sondeando
    rapido cuando llega la orden, en vez de tardar hasta 4 s en recogerla.

    No enciende nada ni habla con la placa: solo deja una marca con caducidad,
    asi que responde 200 siempre y nunca puede parar el flujo de trabajo.
    """
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        if not puesto_id:
            return jsonify({'success': True, 'atendido': False})
        _atencion_marcar(puesto_id)
        return jsonify({'success': True, 'atendido': True, 'segundos': ATENCION_S})
    except Exception as e:
        return error_interno(e, 'Error al avisar de la atención al puesto')


@bp.route('/api/pick-to-light/estado', methods=['GET'])
def api_pick_to_light_estado():
    """Lo que sondea el navegador mientras espera a que saquen la gaveta."""
    try:
        puesto_id = (request.args.get('puesto_id') or '').strip()[:24]
        actual = _estado_cargar().get(puesto_id) or {}
        return jsonify({
            'success': True,
            'led': actual.get('led'),
            'terminal': actual.get('terminal'),
            'gaveta': actual.get('gaveta'),
            'recogida': bool(actual.get('recogida')),
            'devuelta': bool(actual.get('devuelta')),
            'error_led': actual.get('error_led'),
            'intrusas': list(actual.get('intrusas') or []),
            'orden_id': actual.get('orden_id'),
            'uid_esperado': bool(actual.get('uids_esperados')),
            'rfid_confirmado': bool(actual.get('rfid_confirmado')),
            'uid_incorrecto': bool(actual.get('uid_incorrecto')),
            # Quien es la etiqueta que no tocaba (o None si no esta censada):
            # con esto la pantalla dice donde va, o avisa al jefe de linea.
            'uid_incorrecto_info': _info_uid(actual.get('uid_incorrecto'), puesto_id),
            'parpadeo': bool(actual.get('parpadeo')),
            'tipo': actual.get('tipo') or 'terminal',
            # None cuando no hay herramienta en uso, o ya se ha devuelto.
            'herramienta': actual.get('herramienta'),
            # Lo que le falta al modal cuando entra en 'pendiente': hasta que
            # esto sea True la luz no está encendida de verdad (ver /encender).
            'placa_confirmo_luz': bool(actual.get('placa_confirmo_luz')),
            'estado': _calcular_estado_orden(actual),
        })
    except Exception as e:
        return error_interno(e, 'Error al consultar las gavetas')


@bp.route('/api/esp32/rfid/gaveta/orden', methods=['GET'])
def api_pick_to_light_orden():
    """Orden pendiente para el sondeo de una placa que está tras NAT.

    En planta el servidor puede abrir una conexión directa al lector. Desde
    PythonAnywhere no puede llegar a su IP privada, así que la propia placa
    consulta esta ruta y aplica la misma orden de forma local.

    De paso, la placa aprovecha este mismo sondeo (cada 750 ms, ver
    lector_puesto.py) para RECONFIRMAR el estado de la gaveta objetivo
    ('led'/'recogida'/'puesta' como query params). Los avisos inmediatos de
    /api/esp32/rfid/gaveta siguen existiendo por la latencia, pero son un
    POST suelto: si se pierden (un handshake TLS lento hacia PythonAnywhere,
    un corte de wifi de medio segundo), nadie los repite y la app se queda
    sin enterarse de que la sacaron o de que ya la han devuelto. El GET de
    aqui SÍ se repite solo cada 750 ms, así que confirmar también por este
    lado lo autocorrige sin depender de que un único intento llegue.
    """
    try:
        device_id = (request.args.get('device_id') or '').strip().lower()[:64]
        from app.routes.operarios import _operario_tag_captura_para_device
        captura_operario = _operario_tag_captura_para_device(device_id)

        # Un comando de prueba manda sobre la gaveta de trabajo: quien lo ha
        # pedido esta delante del armario mirando que LED se enciende.
        # La logica de los micros va en TODAS las respuestas de este sondeo,
        # tambien en la del comando de prueba: si solo fuera en la normal, una
        # placa que se reinicia mientras alguien prueba el cableado leeria los
        # micros con el criterio equivocado justo durante la prueba.
        micros = _micros_cfg_device(device_id)
        leds_por_gaveta = _leds_por_gaveta_device(device_id)
        brillo = _brillo_cfg_device(device_id)

        puesto_id = _puesto_de_la_placa(device_id)
        esperando_devolucion = bool(
            (_estado_cargar().get(puesto_id) or {}).get('esperando_devolucion')) \
            if puesto_id else False

        # La placa reconfirma en cada sondeo que su herramienta ya esta dentro
        # (el POST suelto de _aplicar_aviso puede perderse, este GET se repite).
        if puesto_id and request.args.get('herr_devuelta') == '1':
            _estado_actualizar(lambda e: _herramienta_devuelta(e, puesto_id))

        pendiente = (_test_cargar().get(device_id) or {})
        if pendiente.get('cmd'):
            respuesta = {'success': True,
                         'test': pendiente['cmd'],
                         'micros': micros,
                         'herramientas': _herramientas_del_puesto(puesto_id),
                         'leds_por_gaveta': leds_por_gaveta,
                         'brillo': brillo,
                         'esperando_devolucion': esperando_devolucion,
                         'test_seq': pendiente.get('seq')}
            if captura_operario:
                respuesta['operario_captura'] = captura_operario
            return jsonify(respuesta)

        try:
            led_reportado = int(request.args.get('led') or 0)
        except (TypeError, ValueError):
            led_reportado = 0
        arg_recogida = request.args.get('recogida') == '1'
        arg_puesta = request.args.get('puesta') == '1'
        intrusas = _parsear_intrusas(request.args.get('intrusas'))

        def _falta_reconfirmar(actual):
            if not actual or led_reportado != actual.get('led'):
                return False
            # La sola presencia de 'led=' coincidiendo con el objetivo ya es
            # la confirmacion de que gavetas.encender() tuvo exito de verdad
            # (con tira conectada): ver ESPERA_CONFIRMACION_PAW_S.
            if not actual.get('placa_confirmo_luz'):
                return True
            if arg_recogida and not actual.get('recogida'):
                return True
            if bool(actual.get('devuelta')) != arg_puesta:
                return True
            return list(actual.get('intrusas') or []) != intrusas

        def _reconfirmar(estado_todo):
            # La placa reconfirma en cada sondeo el estado de SU gaveta. Va bajo
            # el candado del fichero (via _estado_actualizar) para no pisar la
            # reconfirmacion simultanea de otra placa: son claves distintas del
            # mismo dict, pero el fichero se reescribe entero.
            actual = estado_todo.get(puesto_id) or {}
            if led_reportado != actual.get('led'):
                return estado_todo
            actual['placa_confirmo_luz'] = True
            if arg_recogida and not actual.get('recogida'):
                actual['recogida'] = True
                actual['error_led'] = None
            if bool(actual.get('devuelta')) != arg_puesta:
                actual['devuelta'] = arg_puesta
            # La placa manda la lista ENTERA de gavetas abiertas que no tocan,
            # no un cambio suelto: asi el estado no se queda con una intrusa
            # fantasma si se perdio el aviso de que la devolvieron.
            if list(actual.get('intrusas') or []) != intrusas:
                actual['intrusas'] = intrusas
                actual['error_led'] = intrusas[0] if intrusas else None
            estado_todo[puesto_id] = actual
            return _cerrar_si_devuelta(estado_todo, puesto_id)

        estado_todo = _estado_cargar()
        if (puesto_id and led_reportado
                and _falta_reconfirmar(estado_todo.get(puesto_id) or {})):
            estado_todo = _estado_actualizar(_reconfirmar)

        estado = estado_todo.get(puesto_id) if puesto_id else None
        led = (estado or {}).get('led')
        respuesta = {'success': True,
                     'apagar': not bool(led),
                     'led': led,
                     'terminal': (estado or {}).get('terminal') or '',
                     'validas': (estado or {}).get('validas') or [],
                     'herramientas': _herramientas_del_puesto(puesto_id),
                     'micros': micros,
                     'leds_por_gaveta': leds_por_gaveta,
                     'brillo': brillo,
                     'esperando_devolucion': esperando_devolucion,
                     'parpadeo': bool((estado or {}).get('parpadeo')),
                     'herramienta': ({'led': herr['led'], 'modo': herr['modo']}
                                     if (herr := (estado or {}).get('herramienta')) else None),
                     # Con un operario delante la placa sondea rapido; sin
                     # nadie, vuelve sola a su ritmo lento en cuanto caduca
                     # la marca (ver ATENCION_S y _atencion_marcar).
                     'prisa': _atencion_viva(puesto_id),
                     'rfid_modo': _rfid_modo_de(estado or {})}
        if captura_operario:
            respuesta['operario_captura'] = captura_operario
        return jsonify(respuesta)
    except Exception as e:
        return error_interno(e, 'Error al consultar la orden de gaveta')


@bp.route('/api/esp32/rfid/gaveta/test-resultado', methods=['POST'])
def api_pick_to_light_test_resultado():
    """La placa devuelve lo que dio el comando de prueba que recogio sondeando.

    Sin esto el panel se quedaria esperando para siempre, y 'test_micros' no
    tendria por donde devolver que gavetas estan fuera.
    """
    try:
        datos = request.get_json(silent=True) or {}
        device_id = (datos.get('device_id') or '').strip().lower()[:64]
        if not device_id:
            return jsonify({'success': False, 'message': 'Falta device_id'}), 400

        todo = _test_cargar()
        entrada = todo.get(device_id) or {}
        try:
            seq = int(datos.get('seq') or 0)
        except (TypeError, ValueError):
            seq = 0

        # Un resultado de un comando anterior (la placa reintentando tarde) no
        # puede pisar al que el panel esta esperando ahora.
        if seq and seq == int(entrada.get('seq') or 0):
            entrada['resultado'] = datos.get('resultado') or {}
            entrada['resultado_seq'] = seq
            entrada['cmd'] = None      # ya ejecutado: no repetirlo en el sondeo
            todo[device_id] = entrada
            _test_guardar(todo)
        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e, 'Error al recoger el resultado de la prueba')


@bp.route('/api/pick-to-light/test/resultado', methods=['GET'])
@requiere_pin_admin
def api_ptl_test_resultado():
    """Lo que sondea el panel de admin mientras espera a la placa."""
    try:
        device_id = (request.args.get('device_id') or '').strip().lower()[:64]
        try:
            seq = int(request.args.get('seq') or 0)
        except (TypeError, ValueError):
            seq = 0
        entrada = (_test_cargar().get(device_id) or {})
        listo = seq and int(entrada.get('resultado_seq') or 0) == seq
        return jsonify({'success': True, 'listo': bool(listo),
                        'resultado': entrada.get('resultado') if listo else None})
    except Exception as e:
        return error_interno(e, 'Error al consultar el resultado de la prueba')


@bp.route('/api/pick-to-light/probar', methods=['POST'])
@requiere_pin_admin
def api_pick_to_light_probar():
    """Enciende un LED por su numero, para identificar cajones al montar."""
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        terminal = (datos.get('terminal') or '').strip()[:40]
        if not puesto_id and terminal:
            puesto_id = _puesto_del_terminal(terminal)
        apagar = bool(datos.get('apagar'))

        # Mismo criterio que al guardar la gaveta (app/routes/puestos.py): un
        # numero que no se podria guardar tampoco se manda a la placa.
        from app.routes.puestos import _led_gaveta_valido
        led, error_led = _led_gaveta_valido(datos.get('led'))
        if not apagar and (error_led or not led):
            return jsonify({'success': False,
                            'message': error_led or 'Falta el numero de gaveta'}), 400

        device_id, ip = _placa_del_puesto(puesto_id)
        if not device_id:
            mensaje = ('Este puesto no tiene lector asignado en Admin'
                       if puesto_id else
                       'El terminal %s no esta asignado a ninguna maquina, '
                       'asi que no se sabe en que puesto encender la gaveta' % terminal)
            return jsonify({'success': False, 'message': mensaje}), 404

        payload = {'apagar': True} if apagar else {'led': led}
        ok, motivo = _enviar_a_placa(ip, payload, timeout=TIMEOUT_PLACA_PROBAR)
        remoto = not ok and _backend_pythonanywhere()
        if not ok and not remoto:
            return jsonify({'success': False, 'message': motivo}), 502

        if remoto:
            def _prueba(estado):
                if apagar:
                    estado.pop(puesto_id, None)
                else:
                    estado[puesto_id] = {'led': led, 'terminal': '',
                                         'gaveta': 'Prueba LED %d' % led,
                                         'recogida': False, 'error_led': None, 'eventos': []}
                return estado
            _estado_actualizar(_prueba)
        return jsonify({'success': True,
                        'message': 'La placa recibirá la orden por sondeo.' if remoto else ''})
    except Exception as e:
        return error_interno(e, 'Error al probar la gaveta')


# ==================== MODO PRUEBA DE CABLEADO (admin) ====================

def _test_enviar(device_id, ip, comando, extra=None):
    """Manda un comando de prueba a la placa y arma la respuesta del panel.

    Primero se intenta el empuje directo, que es instantaneo. Si no se puede
    llegar a la placa (tipico desde PythonAnywhere: su IP es privada), el
    comando se aparca para el sondeo y el panel espera el resultado con
    /test/resultado en vez de dar un 502 que no se puede arreglar tocando
    la placa.
    """
    ok, motivo, respuesta = _enviar_a_placa_con_datos(ip, comando)
    if ok:
        salida = {'success': True, 'pendiente': False,
                  'estado': respuesta.get('estado')}
        for clave in (extra or ()):
            if clave in respuesta:
                salida[clave] = respuesta[clave]
        return jsonify(salida)

    seq = _test_encolar(device_id, comando)
    return jsonify({'success': True, 'pendiente': True, 'seq': seq,
                    'device_id': device_id,
                    'message': 'La placa recogerá la orden en su próximo sondeo.',
                    'motivo_directo': motivo})


@bp.route('/api/pick-to-light/test/led', methods=['POST'])
@requiere_pin_admin
def api_ptl_test_led():
    """Prueba: enciende un LED concreto con color libre (sin activar flujo normal).

    Acepta device_id o puesto_id; la placa entra en modo prueba y solo la
    desactiva test_fin o un corte de corriente. Sirve para identificar qué
    numero fisico corresponde a cada LED de la tira.
    """
    try:
        datos = request.get_json(silent=True) or {}
        try:
            led = int(datos.get('led') or 0)
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'LED no es un número'}), 400
        if not 1 <= led <= 128:
            return jsonify({'success': False, 'message': 'LED fuera de rango (1-128)'}), 400

        color = datos.get('color') or [180, 180, 180]
        device_id, ip = _resolver_placa_test(datos)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404

        return _test_enviar(device_id, ip, {'test_led': led, 'color': color})
    except Exception as e:
        return error_interno(e, 'Error al probar LED')


@bp.route('/api/pick-to-light/test/todos', methods=['POST'])
@requiere_pin_admin
def api_ptl_test_todos():
    """Prueba: enciende todos los LEDs con el color indicado."""
    try:
        datos = request.get_json(silent=True) or {}
        color = datos.get('color') or [60, 60, 60]
        device_id, ip = _resolver_placa_test(datos)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404

        return _test_enviar(device_id, ip, {'test_todos': True, 'color': color},
                            extra=('gavetas',))
    except Exception as e:
        return error_interno(e, 'Error al encender todos los LEDs')


@bp.route('/api/pick-to-light/test/micros', methods=['POST'])
@requiere_pin_admin
def api_ptl_test_micros():
    """Prueba: lee el estado de todos los micro-interruptores.

    Devuelve qué gavetas están fuera (contacto abierto) y cuáles puestas
    (contacto cerrado a masa). Con todas puestas: 'fuera' vacío, 'puestas'
    = lista completa 1..N. Sacar y poner una gaveta y releer confirma que
    ese micro y ese canal del MCP23017 están bien cableados.
    """
    try:
        datos = request.get_json(silent=True) or {}
        device_id, ip = _resolver_placa_test(datos)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404

        return _test_enviar(device_id, ip, {'test_micros': True},
                            extra=('fuera', 'puestas', 'total', 'canales_error'))
    except Exception as e:
        return error_interno(e, 'Error al leer micro-interruptores')


@bp.route('/api/pick-to-light/micros/config', methods=['GET'])
@requiere_pin_admin
def api_ptl_micros_config_leer():
    """Logica de micros guardada para una placa (NC/NA + canales ignorados)."""
    try:
        device_id, _ = _resolver_placa_test(request.args)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404
        cfg = _micros_cfg_device(device_id)
        return jsonify({'success': True, 'device_id': device_id,
                        'invertir': cfg['invertir'], 'ignorar': cfg['ignorar'],
                        'invertidos': cfg['invertidos'], 'bloques': cfg['bloques'],
                        'canal_max': MICROS_CANAL_MAX})
    except Exception as e:
        return error_interno(e, 'Error al leer la configuración de micros')


@bp.route('/api/pick-to-light/micros/config', methods=['PUT'])
@requiere_pin_admin
def api_ptl_micros_config_guardar():
    """Guarda la logica de micros de una placa y se la empuja si se puede.

    Responde 200 aunque la placa no conteste: el sondeo se la lleva igual en
    unos segundos, y un 502 aqui haria pensar que no se ha guardado nada.
    """
    try:
        from app.routes.sistema import _rfid_devices_actualizar
        datos = request.get_json(silent=True) or {}
        device_id, ip = _resolver_placa_test(datos)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404

        cfg = _micros_cfg_normalizar(datos)
        if 'bloques' not in datos:
            # Los bloques tienen su propio editor (y su aviso de terminales
            # que cambian de sitio): guardar la logica de micros no los toca.
            cfg['bloques'] = _micros_cfg_device(device_id)['bloques']

        def _guardar(devs):
            devs.setdefault(device_id, {})['ptl_micros'] = cfg
            return devs
        _rfid_devices_actualizar(_guardar)

        aplicado, motivo = _enviar_a_placa(ip, {'micros_config': cfg})
        return jsonify({'success': True, 'device_id': device_id,
                        'invertir': cfg['invertir'], 'ignorar': cfg['ignorar'],
                        'invertidos': cfg['invertidos'], 'bloques': cfg['bloques'],
                        'aplicado': aplicado,
                        'message': ('Aplicado en la placa.' if aplicado else
                                    'Guardado. La placa lo cogerá en su próximo '
                                    'sondeo (%s).' % motivo)})
    except Exception as e:
        return error_interno(e, 'Error al guardar la configuración de micros')


@bp.route('/api/pick-to-light/bloques/config', methods=['GET'])
@requiere_pin_admin
def api_ptl_bloques_config_leer():
    """Bloques de entradas de una placa, o una propuesta si aun no tiene."""
    try:
        from app.routes.sistema import _rfid_load_devices
        device_id, _ = _resolver_placa_test(request.args)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404
        dev = (_rfid_load_devices() or {}).get(device_id) or {}
        cfg = _micros_cfg_normalizar(dev.get('ptl_micros'))
        configurado = bool(cfg['bloques'])
        fw = dev.get('fw') or ''
        return jsonify({'success': True, 'device_id': device_id,
                        'configurado': configurado,
                        'bloques': cfg['bloques'] if configurado else _bloques_propuesta(dev, cfg),
                        'ignorar': cfg['ignorar'],
                        'expansores': int(dev.get('expansores') or 0),
                        'gavetas_placa': int(dev.get('gavetas') or 0),
                        'fw': fw, 'fw_bloques': FW_BLOQUES,
                        'fw_soporta': bool(fw) and fw >= FW_BLOQUES,
                        'bloques_max': BLOQUES_MAX})
    except Exception as e:
        return error_interno(e, 'Error al leer los bloques de entradas')


@bp.route('/api/pick-to-light/bloques/config', methods=['PUT'])
@requiere_pin_admin
def api_ptl_bloques_config_guardar():
    """Guarda los bloques de una placa y se los empuja si se puede.

    Si algun terminal asignado cambia de bloque o de puesto, o se queda sin
    LED, responde 409 con la lista y no guarda nada hasta que vuelva con
    'confirmar'. Las asignaciones no se mueven solas: eso lo decide quien
    conoce el armario. Con bloques, 'ignorar' se vacia: las entradas sin
    cablear ahora son entradas deshabilitadas.
    """
    try:
        from app.routes.sistema import _rfid_devices_actualizar, _rfid_load_devices
        datos = request.get_json(silent=True) or {}
        device_id, ip = _resolver_placa_test(datos)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404

        crudo = datos.get('bloques')
        if crudo is not None and not isinstance(crudo, list):
            return jsonify({'success': False,
                            'message': 'Los bloques tienen que ser una lista'}), 400
        bloques = _sanear_bloques(crudo)

        dev = (_rfid_load_devices() or {}).get(device_id) or {}
        cfg = _micros_cfg_normalizar(dev.get('ptl_micros'))
        antes = _posiciones_leds(cfg['bloques'], int(dev.get('gavetas') or 0))
        # Sin bloques la placa vuelve a leer 16 por expansor detectado.
        total_sin = (int(dev.get('expansores') or 0) * ENTRADAS_POR_BLOQUE
                     or int(dev.get('gavetas') or 0))
        despues = _posiciones_leds(bloques, total_sin)

        cambios = _bloques_cambios(dev.get('puesto_id') or '', antes, despues)
        if cambios and not datos.get('confirmar'):
            return jsonify({'success': False, 'requiere_confirmacion': True,
                            'cambios': cambios,
                            'message': ('Hay %d gaveta(s) asignada(s) cuyo LED cambia de '
                                        'bloque o de posición. Revísalas antes de guardar.'
                                        % len(cambios))}), 409

        cfg['invertidos'] = _invertidos_reubicar(cfg['invertidos'], antes, despues,
                                                 datos.get('logica'), cfg['invertir'])
        cfg['bloques'] = bloques
        if bloques:
            cfg['ignorar'] = []

        def _guardar(devs):
            devs.setdefault(device_id, {})['ptl_micros'] = cfg
            return devs
        _rfid_devices_actualizar(_guardar)

        aplicado, motivo = _enviar_a_placa(ip, {'micros_config': cfg})
        return jsonify({'success': True, 'device_id': device_id,
                        'bloques': bloques, 'invertidos': cfg['invertidos'],
                        'total': sum(len(b) for b in bloques) if bloques else total_sin,
                        'cambios': cambios, 'aplicado': aplicado,
                        'message': ('Aplicado en la placa.' if aplicado else
                                    'Guardado. La placa lo cogerá en su próximo '
                                    'sondeo (%s).' % motivo)})
    except Exception as e:
        return error_interno(e, 'Error al guardar los bloques de entradas')


@bp.route('/api/pick-to-light/test/entradas', methods=['POST'])
@requiere_pin_admin
def api_ptl_test_entradas():
    """Modo aprender: entradas en crudo de cada multiplexor.

    Con 'pixel' enciende ese LED de la tira (por posicion, aunque el bloque
    que se aprende aun no tenga sus LEDs contados) y devuelve la foto de
    partida; sin el, solo relee para ver que entrada ha cambiado.
    """
    try:
        datos = request.get_json(silent=True) or {}
        device_id, ip = _resolver_placa_test(datos)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404
        comando = {'test_entradas': True}
        if datos.get('pixel') is not None:
            try:
                pixel = int(datos.get('pixel'))
            except (TypeError, ValueError):
                return jsonify({'success': False, 'message': 'LED no es un número'}), 400
            if not 1 <= pixel <= BLOQUES_MAX * ENTRADAS_POR_BLOQUE:
                return jsonify({'success': False,
                                'message': 'LED fuera de rango (1-%d)'
                                           % (BLOQUES_MAX * ENTRADAS_POR_BLOQUE)}), 400
            comando['pixel'] = pixel
            comando['color'] = datos.get('color') or [180, 180, 180]
        return _test_enviar(device_id, ip, comando, extra=('entradas', 'pixel', 'ok', 'error'))
    except Exception as e:
        return error_interno(e, 'Error al leer las entradas')


@bp.route('/api/pick-to-light/leds/config', methods=['GET'])
@requiere_pin_admin
def api_ptl_leds_config_leer():
    """LEDs fisicos por gaveta guardados para una placa (1 si no hay nada configurado)."""
    try:
        device_id, _ = _resolver_placa_test(request.args)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404
        leds_por_gaveta = _leds_por_gaveta_device(device_id)
        return jsonify({'success': True, 'device_id': device_id,
                        'leds_por_gaveta': leds_por_gaveta,
                        'leds_por_gaveta_max': LEDS_POR_GAVETA_MAX})
    except Exception as e:
        return error_interno(e, 'Error al leer los LEDs por gaveta')


@bp.route('/api/pick-to-light/leds/config', methods=['PUT'])
@requiere_pin_admin
def api_ptl_leds_config_guardar():
    """Guarda los LEDs fisicos por gaveta de una placa y se los empuja si se puede.

    Responde 200 aunque la placa no conteste: el sondeo se lo lleva igual en
    unos segundos, como con la configuracion de micros.
    """
    try:
        from app.routes.sistema import _rfid_devices_actualizar
        datos = request.get_json(silent=True) or {}
        device_id, ip = _resolver_placa_test(datos)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404

        leds_por_gaveta = _leds_por_gaveta_normalizar(datos.get('leds_por_gaveta'))

        def _guardar(devs):
            devs.setdefault(device_id, {})['ptl_leds_por_gaveta'] = leds_por_gaveta
            return devs
        _rfid_devices_actualizar(_guardar)

        aplicado, motivo = _enviar_a_placa(ip, {'leds_config': leds_por_gaveta})
        return jsonify({'success': True, 'device_id': device_id,
                        'leds_por_gaveta': leds_por_gaveta,
                        'aplicado': aplicado,
                        'message': ('Aplicado en la placa.' if aplicado else
                                    'Guardado. La placa lo cogerá en su próximo '
                                    'sondeo (%s).' % motivo)})
    except Exception as e:
        return error_interno(e, 'Error al guardar los LEDs por gaveta')


@bp.route('/api/pick-to-light/brillo/config', methods=['GET'])
@requiere_pin_admin
def api_ptl_brillo_config_leer():
    """Brillo por color guardado para una placa (los valores de siempre si no hay nada)."""
    try:
        device_id, _ = _resolver_placa_test(request.args)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404
        cfg = _brillo_cfg_device(device_id)
        return jsonify({'success': True, 'device_id': device_id,
                        'objetivo': cfg['objetivo'], 'en_uso': cfg['en_uso'],
                        'error': cfg['error'], 'max': BRILLO_MAX})
    except Exception as e:
        return error_interno(e, 'Error al leer el brillo de los LEDs')


@bp.route('/api/pick-to-light/brillo/config', methods=['PUT'])
@requiere_pin_admin
def api_ptl_brillo_config_guardar():
    """Guarda el brillo por color de una placa y se lo empuja si se puede.

    Responde 200 aunque la placa no conteste: el sondeo se lo lleva igual en
    unos segundos, como con la configuracion de micros y de LEDs por gaveta.
    """
    try:
        from app.routes.sistema import _rfid_devices_actualizar
        datos = request.get_json(silent=True) or {}
        device_id, ip = _resolver_placa_test(datos)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404

        cfg = _brillo_cfg_normalizar(datos)

        def _guardar(devs):
            devs.setdefault(device_id, {})['ptl_brillo'] = cfg
            return devs
        _rfid_devices_actualizar(_guardar)

        aplicado, motivo = _enviar_a_placa(ip, {'brillo_config': cfg})
        return jsonify({'success': True, 'device_id': device_id,
                        'objetivo': cfg['objetivo'], 'en_uso': cfg['en_uso'],
                        'error': cfg['error'], 'aplicado': aplicado,
                        'message': ('Aplicado en la placa.' if aplicado else
                                    'Guardado. La placa lo cogerá en su próximo '
                                    'sondeo (%s).' % motivo)})
    except Exception as e:
        return error_interno(e, 'Error al guardar el brillo de los LEDs')


@bp.route('/api/pick-to-light/test/fin', methods=['POST'])
@requiere_pin_admin
def api_ptl_test_fin():
    """Prueba: sale del modo prueba y apaga todos los LEDs."""
    try:
        datos = request.get_json(silent=True) or {}
        device_id, ip = _resolver_placa_test(datos)
        if not device_id:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404

        return _test_enviar(device_id, ip, {'test_fin': True})
    except Exception as e:
        return error_interno(e, 'Error al salir del modo prueba')


# ==================== MAPA DE COBERTURA (admin) ====================

@bp.route('/api/pick-to-light/mapa', methods=['GET'])
@requiere_pin_admin
def api_pick_to_light_mapa():
    """Consola de un puesto: estado del lector + rejilla completa de canales.

    Acepta 'puesto_id' (flujo normal: elegir puesto primero) o 'device_id'
    (compatibilidad con el resto del panel, que ya trabaja con el lector).
    Solo la parte ESTATICA de cada canal (terminal/etiqueta/RFID): el estado
    en vivo (abierta/cerrada, error de expansor) lo trae ya el sondeo de
    /test/micros existente, que el panel cruza con esto en el navegador para
    no duplicar trafico hacia la placa.
    """
    try:
        from app.routes.sistema import _rfid_load_devices
        device_id = (request.args.get('device_id') or '').strip().lower()[:64]
        puesto_id_pedido = (request.args.get('puesto_id') or '').strip()[:24]

        devices = _rfid_load_devices() or {}
        dev = None
        if device_id:
            dev = devices.get(device_id)
        elif puesto_id_pedido:
            for did, d in devices.items():
                if d.get('puesto_id') == puesto_id_pedido:
                    device_id, dev = did, d
                    break
        if not dev:
            return jsonify({'success': False, 'message': 'Lector no encontrado'}), 404

        puesto_id = dev.get('puesto_id') or ''
        total = _total_gavetas(dev)
        asignados = _canales_del_puesto(puesto_id) if puesto_id else {}
        canales = [{'canal': canal,
                    'terminal': (asignados.get(canal) or {}).get('terminal'),
                    'gaveta': (asignados.get(canal) or {}).get('gaveta'),
                    'tipo': (asignados.get(canal) or {}).get('tipo') or 'terminal',
                    'rfid': bool((asignados.get(canal) or {}).get('uid_rfid')
                                 or (asignados.get(canal) or {}).get('uid_rfid_2'))}
                  for canal in range(1, total + 1)]

        # Terminales de las maquinas de este puesto que aun no tienen canal:
        # son los unicos que tiene sentido ofrecer al asignar uno nuevo.
        terminales_disponibles = []
        if puesto_id:
            asignados_ya = {info['terminal'] for info in asignados.values()}
            filas = db.session.execute(text("""
                SELECT DISTINCT mt.terminal_codigo, m.nombre
                FROM maquinas_terminales mt
                JOIN maquinas m ON m.id = mt.maquina_id
                WHERE m.puesto_id = :puesto_id AND mt.activo = 1
                ORDER BY mt.terminal_codigo
            """), {'puesto_id': puesto_id}).fetchall()
            terminales_disponibles = [{'terminal': fila[0], 'maquina': fila[1]}
                                      for fila in filas if fila[0] not in asignados_ya]

        # Maquinas MANUALES de este puesto, para listarlas al asignar una
        # "herramienta" en vez de dejar un campo de texto libre. Las
        # automaticas/semiautomaticas no se cogen ni se pasan por el lector,
        # asi que no tiene sentido ofrecerlas aqui.
        maquinas_disponibles = []
        if puesto_id:
            filas_maq = db.session.execute(text("""
                SELECT nombre FROM maquinas
                WHERE puesto_id = :puesto_id AND activo = 1 AND tipo_operacion = 'MANUAL'
                ORDER BY nombre
            """), {'puesto_id': puesto_id}).fetchall()
            maquinas_disponibles = [fila[0] for fila in filas_maq]

        online = False
        try:
            # Mismo margen (90s) que Admin -> Lectores RFID: el latido se
            # manda cada 60s, asi que un par de vueltas de margen evita
            # parpadeos de "sin contacto" por una peticion tardia suelta.
            online = (datetime.now() - datetime.fromisoformat(dev.get('last_seen', ''))
                     ).total_seconds() < 90
        except Exception:
            pass

        return jsonify({
            'success': True, 'device_id': device_id,
            'puesto_id': puesto_id, 'puesto_nombre': dev.get('puesto_nombre') or '',
            'dispositivo': {
                'nombre': dev.get('nombre') or '', 'ip': dev.get('ip') or '',
                'last_seen': dev.get('last_seen') or '', 'expansores': int(dev.get('expansores') or 0),
                'ptl_http': dev.get('ptl_http'), 'en_prueba': bool(dev.get('en_prueba')),
                'fw': dev.get('fw') or '', 'online': online,
            },
            'total_gavetas': total, 'canales': canales,
            'terminales_disponibles': terminales_disponibles,
            'maquinas_disponibles': maquinas_disponibles,
        })
    except Exception as e:
        return error_interno(e, 'Error al construir el mapa de cobertura')


# ============ INFORME DE CORRESPONDENCIA LED-MICRO (admin) ============
#
# Solo diagnostico: la prueba guiada nunca toca terminales_gavetas sola. Se
# guarda unicamente el ULTIMO informe por placa, "de forma sencilla" como se
# pidio; si mas adelante hace falta historial, esto es lo primero a cambiar.

def _correspondencia_file():
    base = current_app.config.get('DATA_DIR') or os.path.join(
        os.path.dirname(current_app.root_path), 'data')
    return os.path.join(base, 'pick_to_light_correspondencia.json')


def _correspondencia_cargar():
    return cargar(_correspondencia_file(), {})


def _correspondencia_guardar(datos):
    guardar(_correspondencia_file(), datos)


@bp.route('/api/pick-to-light/correspondencia/informe', methods=['POST'])
@requiere_pin_admin
def api_ptl_guardar_informe():
    """Guarda el ultimo informe de la prueba guiada LED-micro de esta placa."""
    try:
        from app.routes.sistema import _rfid_load_devices
        datos = request.get_json(silent=True) or {}
        device_id = (datos.get('device_id') or '').strip().lower()[:64]
        if not device_id:
            return jsonify({'success': False, 'message': 'Falta device_id'}), 400

        dev = (_rfid_load_devices() or {}).get(device_id) or {}
        informe = {
            'fecha': datetime.now().isoformat(),
            'device_id': device_id,
            'puesto_id': dev.get('puesto_id') or '',
            'puesto_nombre': dev.get('puesto_nombre') or '',
            'cancelado': bool(datos.get('cancelado')),
            'resumen': datos.get('resumen') or {},
            'detalle': datos.get('detalle') or [],
        }
        todo = _correspondencia_cargar()
        todo[device_id] = informe
        _correspondencia_guardar(todo)

        # Los cruces y las gavetas sin respuesta detectados en la prueba
        # guiada tambien cuentan como incidencia de trazabilidad, no solo
        # como fila del informe (que solo guarda el ultimo, este historial no).
        puesto_id = informe['puesto_id']
        for fila in informe['detalle']:
            if not isinstance(fila, dict):
                continue
            resultado = fila.get('resultado')
            if resultado == 'cruzado':
                _registrar_incidencia(puesto_id, fila.get('canal'), fila.get('terminal'),
                                      'canal_cruzado', 'abrio_canal=%s' % fila.get('abrio_canal'))
            elif resultado == 'sin_respuesta':
                _registrar_incidencia(puesto_id, fila.get('canal'), fila.get('terminal'),
                                      'micro_sin_respuesta')
        if informe['cancelado']:
            _registrar_incidencia(puesto_id, None, None, 'cancelacion', 'prueba de correspondencia')

        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e, 'Error al guardar el informe')


@bp.route('/api/pick-to-light/correspondencia/informe', methods=['GET'])
@requiere_pin_admin
def api_ptl_obtener_informe():
    """Ultimo informe guardado de esta placa, o None si nunca se hizo la prueba."""
    try:
        device_id = (request.args.get('device_id') or '').strip().lower()[:64]
        informe = _correspondencia_cargar().get(device_id) if device_id else None
        return jsonify({'success': True, 'informe': informe})
    except Exception as e:
        return error_interno(e, 'Error al obtener el informe')


# ==================== INCIDENCIAS (trazabilidad) ====================

INCIDENCIA_TIPOS = {'rfid_incorrecto', 'rfid_bypass', 'rfid_timeout',
                    'canal_cruzado', 'micro_sin_respuesta', 'cancelacion'}


@bp.route('/api/pick-to-light/incidencia', methods=['POST'])
def api_pick_to_light_incidencia():
    """El operario reporta un bypass o un timeout de RFID durante el trabajo.

    Sin pin de admin a propósito: la manda la pantalla de engastado, no
    Admin. El tipo va restringido a los conocidos para no llenar la tabla de
    basura si algo en el JS manda cualquier cosa.
    """
    try:
        datos = request.get_json(silent=True) or {}
        puesto_id = (datos.get('puesto_id') or '').strip()[:24]
        tipo = (datos.get('tipo') or '').strip()[:30]
        if tipo not in INCIDENCIA_TIPOS:
            return jsonify({'success': False, 'message': 'Tipo de incidencia no reconocido'}), 400

        actual = _estado_cargar().get(puesto_id) or {}
        _registrar_incidencia(puesto_id, actual.get('led'), actual.get('terminal'), tipo,
                              (datos.get('detalle') or '')[:200] or None)
        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e, 'Error al registrar la incidencia')


@bp.route('/api/pick-to-light/incidencias', methods=['GET'])
@requiere_pin_admin
def api_pick_to_light_incidencias():
    """Historial de incidencias, lo más reciente primero."""
    try:
        puesto_id = (request.args.get('puesto_id') or '').strip()[:24]
        try:
            limite = min(200, max(1, int(request.args.get('limit') or 50)))
        except (TypeError, ValueError):
            limite = 50

        sql = """
            SELECT id, puesto_id, canal, terminal_codigo, tipo, detalle, created_at
            FROM pick_to_light_incidencias
        """
        parametros = {'limite': limite}
        if puesto_id:
            sql += " WHERE puesto_id = :puesto_id"
            parametros['puesto_id'] = puesto_id
        sql += " ORDER BY id DESC LIMIT :limite"

        filas = db.session.execute(text(sql), parametros).fetchall()
        incidencias = [{'id': f[0], 'puesto_id': f[1], 'canal': f[2], 'terminal': f[3],
                        'tipo': f[4], 'detalle': f[5], 'fecha': f[6]} for f in filas]
        return jsonify({'success': True, 'incidencias': incidencias})
    except Exception as e:
        return error_interno(e, 'Error al consultar las incidencias')


# ==================== LO QUE MANDA LA PLACA ====================

@bp.route('/api/esp32/rfid/gaveta', methods=['POST'])
def api_esp32_rfid_gaveta():
    """Aviso de la placa: una gaveta se ha sacado o se ha devuelto.

    'resultado' lo decide la propia placa, que es quien tiene el dato al
    instante: ok (la correcta), equivocada, corregida, devuelta, sin_objetivo
    o arranque.
    """
    try:
        from app.routes.sistema import (_esp32_device_id, _rfid_devices_actualizar,
                                        _rfid_registrar_dispositivo)
        datos = request.get_json(silent=True) or {}
        device_id = _esp32_device_id(datos.get('device_id'))
        if not device_id:
            return jsonify({'success': False, 'message': 'Falta device_id'}), 400

        resultado = (datos.get('resultado') or '').strip()[:20]
        try:
            led = int(datos.get('led') or 0)
        except (TypeError, ValueError):
            led = 0
        fuera = bool(datos.get('fuera'))

        # El aviso vale tambien de latido, y de paso deja escrito cuantas
        # gavetas tiene la placa para poder verlo en Admin sin ir al puesto.
        _rfid_registrar_dispositivo(device_id)
        try:
            n_gavetas = int(datos.get('gavetas') or 0)
        except (TypeError, ValueError):
            n_gavetas = 0
        # 'expansores' in datos distingue "no vino el campo" (firmware viejo,
        # no tocar lo que ya hubiera) de "vino a 0" (la placa esclava se ha
        # quedado sin 5V y hay que reflejarlo, no dejar el valor antiguo).
        if 'expansores' in datos:
            try:
                n_expansores = int(datos.get('expansores') or 0)
            except (TypeError, ValueError):
                n_expansores = 0
        else:
            n_expansores = None
        # 'http' dice si la placa consiguio abrir su puerto 80. Una placa que
        # detecta los expansores pero no puede escuchar se ve igual de sana
        # desde Admin, y el unico sintoma es un ConnectionRefusedError al
        # empujarle una orden: guardarlo evita diagnosticar a ciegas.
        puerto_abierto = datos.get('http')
        en_prueba = datos.get('en_prueba')
        if n_gavetas or n_expansores is not None or puerto_abierto is not None or en_prueba is not None:
            def _touch(devs):
                dev = devs.setdefault(device_id, {})
                if n_gavetas:
                    dev['gavetas'] = n_gavetas
                if n_expansores is not None:
                    dev['expansores'] = n_expansores
                if puerto_abierto is not None:
                    dev['ptl_http'] = bool(puerto_abierto)
                if en_prueba is not None:
                    dev['en_prueba'] = bool(en_prueba)
                return devs
            _rfid_devices_actualizar(_touch)

        puesto_id = _puesto_de_la_placa(device_id)
        if not puesto_id:
            # Un lector sin puesto asignado no tiene a quien avisar; el latido
            # de arriba ya se ha guardado, que es lo que necesita Admin.
            return jsonify({'success': True})

        def _aplicar_aviso(estado):
            if resultado == 'herramienta_devuelta':
                # La herramienta de la maquina ha vuelto a su sitio: se acabo
                # el rojo. No toca nada de la orden en curso.
                return _herramienta_devuelta(estado, puesto_id)
            actual = estado.get(puesto_id) or {}
            intrusas = set(actual.get('intrusas') or [])
            if resultado == 'ok' and led and led == actual.get('led'):
                actual['recogida'] = True
                actual['devuelta'] = False
                actual['error_led'] = None
            elif resultado == 'devuelta' and led and led == actual.get('led'):
                actual['devuelta'] = True
            elif resultado == 'equivocada':
                intrusas.add(led)
            elif resultado == 'corregida':
                intrusas.discard(led)
            actual['intrusas'] = sorted(intrusas)
            actual['error_led'] = actual['intrusas'][0] if actual['intrusas'] else None

            eventos = (actual.get('eventos') or [])
            eventos.append({'led': led, 'fuera': fuera, 'resultado': resultado})
            actual['eventos'] = eventos[-MAX_EVENTOS_PUESTO:]
            estado[puesto_id] = actual
            return _cerrar_si_devuelta(estado, puesto_id)
        _estado_actualizar(_aplicar_aviso)

        return jsonify({'success': True})
    except Exception as e:
        return error_interno(e, 'Error al registrar el aviso de gaveta')
