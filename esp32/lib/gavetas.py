# gavetas.py -- Pick-to-light de gavetas para la placa lectora RFID.
#
# Enciende el LED de la gaveta que el operario acaba de elegir en engastado y
# vigila los micro-interruptores que dicen si cada gaveta esta puesta o fuera.
# El esquema electrico esta en esp32/HARDWARE_PLACA_MASTER.md (placa expansora)
# y esp32/HARDWARE_EXPANSORES_MCP23017.md (direcciones I2C).
#
# Dos ideas gobiernan este fichero:
#
# 1. ES OPCIONAL. Si no hay expansores en el bus I2C, crear() devuelve None y
#    la placa se comporta exactamente como antes. La misma version de firmware
#    vale para los lectores que llevan gavetas y para los que no, sin
#    configurar nada por placa (igual que el lector NFC opcional del carro).
#
# 2. NADA BLOQUEA. actualizar() se llama desde el bucle principal, que tambien
#    lee tarjetas: ni un sleep largo, ni un accept() que espere. El zumbido de
#    "gaveta equivocada" es una maquina de estados, no un bucle de pitidos.
#
# Quien decide si la gaveta es la correcta es ESTA placa, no el servidor: el
# operario ya tiene la mano en el cajon y no puede esperar a un ida y vuelta.

import socket
import time

from machine import Pin, SoftI2C

import mcp23017

try:
    import neopixel
except ImportError:      # firmware de MicroPython sin el modulo
    neopixel = None

try:
    import http_client
    import backend_config as backend_cfg
except ImportError:      # sin red no se avisa al servidor, pero las luces van
    http_client = None
    backend_cfg = None

EVENTO_PATH = "/api/esp32/rfid/gaveta"

# Pines por defecto. Se pueden cambiar en wifi_config.py, pero van con getattr
# para que las placas ya instaladas cojan el OTA sin visita con cable USB.
LED_PIN_DEF = 13
SDA_PIN_DEF = 21
SCL_PIN_DEF = 26

# Colores ya atenuados: un WS2813 a tope deslumbra a medio metro y se come
# 60 mA por pixel. Con estos valores un puesto entero encendido no llega a 1 A
# por LED fisico. Con varios LEDs por gaveta (ver LEDS_POR_GAVETA_MAX /
# configurar_leds) el consumo sube en proporcion, pero la fuente de cada
# puesto es de 5V/10A: sigue sobrando margen, esto es solo para no deslumbrar.
COLOR_OBJETIVO = (0, 70, 0)     # verde: la gaveta a la que hay que ir
COLOR_EN_USO   = (0, 0, 90)     # azul: sacada y en uso
COLOR_ERROR    = (110, 0, 0)    # rojo: esta no era
COLOR_APAGADO  = (0, 0, 0)

# Brillo por color, configurable por placa desde Admin (ver configurar_brillo).
# Cada valor es la intensidad del UNICO canal no nulo de ese color (verde para
# objetivo, azul para en_uso, rojo para error): siguen siendo monocromaticos,
# no RGB libre. BRILLO_MAX es el mismo tope de seguridad de siempre, bien por
# debajo de 255, para que nadie pueda subir el brillo hasta deslumbrar.
# BRILLO_DEFECTO coincide EXACTAMENTE con los COLOR_* de arriba: una placa o
# un servidor sin esta configuracion se comporta igual que antes de que
# existiera.
BRILLO_MAX = 200
BRILLO_DEFECTO = {'objetivo': 70, 'en_uso': 90, 'error': 110}

PUERTO_HTTP = 80
REINTENTO_SERVIDOR_MS = 5000  # cada cuanto se reintenta abrir el puerto 80
TIMEOUT_PETICION_S = 1      # leer la peticion ya recibida es cosa de ms
MAX_CUERPO = 512            # el JSON que manda el PC son unos 30 bytes
INTERVALO_MICROS_MS = 40    # cada cuanto se relee el bus I2C
ANTIRREBOTE_MS = 80         # un micro rebota unos ms al abrir y al cerrar

# Avisos del zumbador: secuencias de (nota, ms), con nota 0 = silencio. Con un
# zumbador ACTIVO todas las notas suenan igual, asi que lo que distingue un
# aviso de otro es el RITMO -- mismo idioma que la pantalla del carro
# (main_wifi.py) y que el propio lector (lector_puesto.py).
#
# El aviso de recogida era antes un tono liso de 120 ms, que es exactamente la
# misma textura que cada golpe de la alarma de abajo: confirmar sonaba igual
# que equivocarse. Ahora son dos toques cortos que SUBEN, y la devolucion los
# mismos al reves.
_DO = 2093
_MI = 2637
_SOL = 3136
_FA = 1397

PATRON_COGIDA = ((_MI, 40), (0, 30), (_SOL, 70))     # sube: "bien, es esa"
PATRON_DEVUELTA = ((_SOL, 70), (0, 30), (_DO, 40))   # baja: "cerrado"
PATRON_AVISO = ((_MI, 60),)                           # pitidito: "devuelve lo que falta"
AVISO_DEVOLUCION_MS = 4000  # cada cuanto se repite mientras falte algo por devolver

# Alarma de gaveta robada: corta y rapida molesta mucho mas que un pitido
# largo, y es la unica forma de que alguien suelte el cajon y lo devuelva.
# Grave y repetida sin fin: no se puede confundir con los dos avisos de
# arriba, que son agudos y se acaban solos.
NOTA_ALARMA = _FA
ZUMBIDO_ON_MS = 120
ZUMBIDO_OFF_MS = 90
PARPADEO_MS = 250           # el rojo de la gaveta robada parpadea, no fijo
TIMEOUT_AVISO_S = 2         # avisar al servidor no puede frenar el bucle
# Red de seguridad del modo prueba: si Admin cierra la pestaña o se corta la
# red a medio probar un cableado, nadie manda mas comandos de prueba y la
# placa se quedaria con un LED encendido para siempre sin esto.
TEST_TIMEOUT_MS = 5 * 60 * 1000

# Cuantos pixels fisicos de la tira representan una sola gaveta. La mayoria
# de los puestos llevan 1 (un LED = una gaveta); el primer puesto piloto
# recablea a 3 para verse mejor desde lejos. Es configurable por placa desde
# Admin (ver configurar_leds), con 1 como valor por defecto seguro: una placa
# recien montada o un servidor viejo que no manda nada se comporta igual que
# siempre.
LEDS_POR_GAVETA_DEFECTO = 1
LEDS_POR_GAVETA_MAX = 16

# Bloques de entradas: un bloque por multiplexor MCP23017, como mucho 16 LEDs
# cada uno. El bloque lo fija la DIRECCION I2C (puentes A0-A2), no el orden en
# que contesten: 0x20 es el master, 0x21 el slave 1, 0x22 el slave 2... Asi un
# slave que se desconecta sale como "sin respuesta" y no corre la numeracion
# de los que van detras.
#
# Cada bloque es la lista de entradas (1..16, GPA0..GPB7) en el orden de sus
# LEDs: [3, 1, 2] = el primer LED del bloque lee la entrada 3, el segundo la
# 1 y el tercero la 2. Las entradas que no salen en la lista estan
# deshabilitadas y NO tienen LED: los LEDs van seguidos en la tira, asi que el
# primer LED del slave 1 es el siguiente al ultimo del master.
#
# Entrada 0 = LED SIN SENSOR: el LED existe y conserva su numero (los demas no
# se mueven), pero no se lee nada para el, como un canal de 'ignorar'. Es lo
# que se pone cuando un micro falla: se deja de usar sin renumerar el armario.
#
# Sin bloques (None) la placa lee como siempre: 16 gavetas por expansor
# detectado, entrada n = LED n. Toda la logica de mas abajo habla en numero
# de gaveta (= LED); la traduccion a expansor y entrada esta solo en
# _entradas() y _leer_micros().
DIRECCION_MASTER = 0x20
BLOQUES_MAX = 8


def _bloques_de(crudo):
    """Lista de bloques saneada, o None si no viene ninguno (lectura de siempre)."""
    if not isinstance(crudo, (list, tuple)) or not crudo:
        return None
    bloques = []
    for bloque in crudo[:BLOQUES_MAX]:
        entradas = []
        for valor in (bloque if isinstance(bloque, (list, tuple)) else ()):
            try:
                entrada = int(valor)
            except (TypeError, ValueError):
                continue
            if entrada == 0 or (1 <= entrada <= mcp23017.CANALES and entrada not in entradas):
                entradas.append(entrada)   # 0 = LED sin sensor, puede repetirse
        bloques.append(entradas[:mcp23017.CANALES])
    return bloques


class Gavetas:
    def __init__(self, expansores, tira, buzzer, device_id, led_pin=None):
        self.expansores = expansores
        self.tira = tira
        self.buzzer = buzzer
        self.device_id = device_id
        self.bloques = None         # sin bloques: 16 por expansor, en orden
        self._mapa = None           # (gaveta, expansor, bit) con bloques
        self.n_gavetas = mcp23017.CANALES * len(expansores)
        # Objeto Pin de la tira, guardado para poder recrear el NeoPixel con
        # otra longitud cuando cambia leds_por_gaveta (ver configurar_leds).
        self._led_pin = led_pin
        self.leds_por_gaveta = LEDS_POR_GAVETA_DEFECTO
        self.brillo = dict(BRILLO_DEFECTO)

        self.objetivo = None        # numero de gaveta que hay que abrir
        self.terminal = ""          # terminal en curso, solo para el display
        self.recogida = False       # ya se abrio la correcta
        self.equivocadas = set()    # gavetas mal abiertas y aun sin devolver
        # Fase de "toca devolver la gaveta": la marca la pantalla del carro
        # cuando el operario termina el terminal (ver marcar_espera_devolucion).
        # Con esto activo el objetivo parpadea en azul hasta que lo devuelven.
        self.esperando_devolucion = False
        # Verde parpadeando en vez de fijo mientras el objetivo sigue dentro:
        # "cogela ya". Lo marca el servidor al elegir carro (ver
        # marcar_parpadeo); fijo significa "es tuya pero aun no hace falta".
        self.parpadeo = False
        # Herramienta de la maquina elegida: segunda luz INDEPENDIENTE del
        # objetivo (que es la gaveta del terminal). Azul fijo mientras se usa
        # (herr_modo 'en_uso'), azul parpadeando cuando toca devolverla
        # ('devolver') hasta que su micro dice que ha vuelto (herr_devuelta),
        # y verde fijo al confirmarlo: los mismos colores y modos que la
        # gaveta de un terminal.
        self.herr = None
        self.herr_modo = None
        self.herr_devuelta = False
        self.herramientas = set()
        self._aviso_hasta_ms = 0
        # Gaveta que solo es valida porque es el objetivo (el servidor no la
        # incluye en 'validas': una herramienta cogida es normal que este
        # fuera). Al apagar se quita, para no vigilarla como gaveta robada.
        self._extra_valida = None
        # Numeros de LED con un terminal de verdad detras, segun el servidor.
        # None = sin lista todavia (firmware recien arrancado o servidor
        # viejo): no se restringe nada, que es como se comportaba siempre.
        self.validas = None
        # Canales de un expansor que no respondio en la ultima lectura I2C:
        # no son "gaveta fuera", son un fallo de lectura (cable/expansor).
        self.canales_error = set()

        # Lectura de los micros: por defecto, lo de siempre (ver _leer_micros).
        # El servidor puede cambiarlo por placa (Admin -> Pick-to-Light) y llega
        # por el sondeo de /api/esp32/rfid/gaveta/orden o empujado al puerto 80.
        # Con los dos valores por defecto el comportamiento es EXACTAMENTE el de
        # antes de que esto existiera: volver atras es dejarlos como estan aqui.
        self.invertir = False       # True = micro normalmente abierto (NA)
        self.ignorar = set()        # canales sin cablear: ni fuera, ni alarma
        # Canales concretos con la logica AL REVES del resto de la placa: sirve
        # para mezclar en un mismo expansor gavetas normales (NC = dentro) con
        # sensores de herramienta (GND = fuera, la polaridad contraria). Con
        # 'invertir' ya no basta porque ese es global a los 16 canales; esto
        # invierte solo los de la lista, encima del criterio general.
        self.invertidos = set()

        self.fuera = set()
        self.fuera = self._leer_micros()   # foto inicial: lo que ya estaba fuera
        self._ultima_lectura_ms = time.ticks_ms()
        self._cambio_pendiente = {}        # gaveta -> ticks del primer cambio

        self._zumbido_hasta_ms = 0
        self._zumbido_encendido = False
        self._patron = None         # aviso corto en curso (ver _lanzar)
        self._patron_paso = 0
        self._patron_hasta_ms = 0
        self._parpadeo_hasta_ms = 0
        self._parpadeo_encendido = True

        self._en_prueba = False   # modo prueba de cableado
        self._prueba_desde_ms = 0    # para la caducidad de seguridad, ver TEST_TIMEOUT_MS
        self._reintento_servidor_ms = 0

        self._servidor = self._abrir_servidor()
        self._apagar_tira()
        # Un aviso de arranque para que Admin -> Lectores RFID sepa cuantas
        # gavetas tiene esta placa sin esperar a que alguien abra un cajon.
        self._avisar(0, False, "arranque")

    # ── Hardware ────────────────────────────────────────────────────────────

    def _leer_micros(self):
        """Conjunto de gavetas (1..N) que estan FUERA ahora mismo.

        Con el pull-up interno del MCP23017, un contacto cerrado a masa lee 0 y
        uno abierto lee 1: por defecto 1 = gaveta fuera (micro normalmente
        cerrado, que es como esta montada la planta). Con self.invertir el
        criterio es el contrario, para micros normalmente abiertos.

        Los canales de self.ignorar no se miran: un canal sin microinterruptor
        cableado flota en alto por el pull-up y se leeria como "gaveta fuera"
        todo el rato. Ignorarlos es lo que permite probar en banco con solo
        unos pocos micros conectados.

        Los canales de self.invertidos leen con la logica AL REVES del resto
        de la placa (ver el comentario en __init__): se decide primero con el
        criterio general (self.invertir) y LUEGO se da la vuelta solo a esos
        canales, antes de mirar si el resultado cuenta como "fuera".

        De paso deja en self.canales_error los canales de un expansor que no
        respondio esta vez: sin esto, Admin no puede distinguir "todas
        puestas" de "no se puede leer este trozo del bus I2C".
        """
        fuera = set()
        errores = set()
        lecturas = {}   # id(expansor) -> bits, o None si no contesto
        for gaveta, exp, bit in self._entradas():
            if gaveta in self.ignorar or bit is None:
                continue    # canal sin cablear o LED sin sensor: no se mira
            if exp is None:
                # Bloque configurado cuyo multiplexor no esta en el bus: sus
                # gavetas no se pueden leer, pero conservan su numero.
                errores.add(gaveta)
                continue
            clave = id(exp)
            if clave not in lecturas:
                try:
                    bits = exp.leer()
                    if self.invertir:
                        bits = ~bits & 0xFFFF
                except Exception as e:
                    # Un expansor que no contesta no puede tumbar a los demas
                    # ni inventarse que le han sacado las gavetas de golpe.
                    print("Gavetas: expansor 0x%02X no responde:" % exp.direccion, e)
                    bits = None
                lecturas[clave] = bits
            bits = lecturas[clave]
            if bits is None:
                errores.add(gaveta)
                continue
            abierto = bool(bits & (1 << bit))    # 1 = contacto abierto
            if gaveta in self.invertidos:
                abierto = not abierto
            if abierto:
                fuera.add(gaveta)
        self.canales_error = errores
        # Sin lectura no hay movimiento confirmado: conserva la ultima foto
        # de esos canales, pero sigue exponiendo el fallo a Admin.
        fuera.update(self.fuera & errores)
        return fuera

    def _entradas(self):
        """(gaveta, expansor, bit) de cada gaveta de la placa, en orden.

        Sin bloques se calcula al vuelo, como se leyo siempre: expansor a
        expansor en el orden detectado, bit n = gaveta n. Con bloques es el
        mapa ya montado (ver _construir_mapa); expansor None = multiplexor
        configurado que no esta en el bus.
        """
        if self._mapa is not None:
            return self._mapa
        entradas = []
        for indice, exp in enumerate(self.expansores):
            base = indice * mcp23017.CANALES
            for bit in range(mcp23017.CANALES):
                entradas.append((base + bit + 1, exp, bit))
        return entradas

    def _construir_mapa(self, bloques):
        """Mapa gaveta -> (expansor, bit) a partir de los bloques del servidor."""
        por_direccion = {}
        for exp in self.expansores:
            por_direccion[exp.direccion] = exp
        mapa = []
        for indice, entradas in enumerate(bloques):
            exp = por_direccion.get(DIRECCION_MASTER + indice)
            for entrada in entradas:
                # 0 = LED sin sensor: cuenta para la tira, no se lee.
                mapa.append((len(mapa) + 1, exp, entrada - 1 if entrada else None))
        return mapa

    def _aplicar_bloques(self, bloques):
        """Cambia el mapa de entradas y, si cambia el total, la longitud de la tira.

        No reacomoda nada de la logica: el objetivo, la herramienta y las
        validas son numeros de LED y la tira no se ha movido. Solo se apaga
        lo que haya quedado fuera del total nuevo.
        """
        self.bloques = bloques
        self._mapa = self._construir_mapa(bloques) if bloques is not None else None
        total = len(self._mapa) if self._mapa is not None else (
            mcp23017.CANALES * len(self.expansores))
        if total == self.n_gavetas:
            return False
        self.n_gavetas = total
        self._recrear_tira()
        if self.objetivo is not None and self.objetivo > total:
            self.apagar()
        if self.herr is not None and self.herr > total:
            self.herr = None
            self.herr_modo = None
            self.herr_devuelta = False
        return True

    def _recrear_tira(self):
        """Tira con la longitud que piden n_gavetas y leds_por_gaveta.

        Antes de soltar la tira vieja la apaga entera: si la nueva es mas
        corta, los pixels del final se quedarian encendidos para siempre.
        """
        if self.tira is None or self._led_pin is None or neopixel is None:
            return False
        try:
            nueva = neopixel.NeoPixel(
                self._led_pin, max(1, self.n_gavetas * self.leds_por_gaveta))
        except Exception as e:
            print("Gavetas: no se pudo recrear la tira:", e)
            return False
        self._apagar_tira()
        self.tira = nueva
        self._repintar()
        return True

    def configurar_micros(self, cfg):
        """Aplica la configuracion de lectura de micros que manda el servidor.

        Devuelve True si algo ha cambiado. Al cambiar hay que volver a hacer la
        foto de lo que esta fuera: si no, el primer sondeo despues del cambio
        veria las 16 gavetas "cambiando de estado" a la vez y soltaria la
        alarma de gaveta robada por cada una.

        Nunca lanza: una configuracion rara del servidor no puede dejar sin
        pick-to-light a un puesto que funcionaba.
        """
        try:
            invertir = bool(cfg.get("invertir"))
            ignorar = set()
            for crudo in (cfg.get("ignorar") or ()):
                try:
                    ignorar.add(int(crudo))
                except (TypeError, ValueError):
                    continue
            invertidos = set()
            for crudo in (cfg.get("invertidos") or ()):
                try:
                    invertidos.add(int(crudo))
                except (TypeError, ValueError):
                    continue
            # Un servidor viejo no manda 'bloques': lectura de siempre.
            bloques = _bloques_de(cfg.get("bloques"))
        except Exception as e:
            print("Gavetas: configuracion de micros no valida:", e)
            return False

        if (invertir == self.invertir and ignorar == self.ignorar
                and invertidos == self.invertidos and bloques == self.bloques):
            return False

        self.invertir = invertir
        self.ignorar = ignorar
        self.invertidos = invertidos
        total_cambiado = False
        if bloques != self.bloques:
            total_cambiado = self._aplicar_bloques(bloques)
        print("Gavetas: micros invertir=%s ignorar=%s invertidos=%s bloques=%s (%d gavetas)" % (
            invertir, sorted(ignorar), sorted(invertidos), bloques, self.n_gavetas))

        # Rebase: foto nueva y a empezar de cero con los cambios pendientes.
        self._cambio_pendiente = {}
        self.fuera = self._leer_micros()
        self.recogida = bool(self.objetivo and self.objetivo in self.fuera)
        for gaveta in list(self.equivocadas):
            if gaveta not in self.fuera or not self._es_gaveta_real(gaveta):
                self.equivocadas.discard(gaveta)
                self._pintar(gaveta, COLOR_APAGADO)
        if not self.equivocadas:
            self._parar_zumbido()
        if total_cambiado:
            # Admin -> Lectores RFID cuenta las gavetas con lo que dice la
            # placa: sin este aviso seguiria viendo el total de antes.
            self._avisar(0, False, "config")
        return True

    def configurar_herramientas(self, cfg):
        """Sincroniza los canales de herramientas manuales censados en el puesto."""
        herramientas = set()
        for valor in (cfg or ()):
            try:
                canal = int(valor)
            except (TypeError, ValueError):
                continue
            if 1 <= canal <= self.n_gavetas:
                herramientas.add(canal)

        cambiado = herramientas != self.herramientas
        anteriores = self.herramientas
        self.herramientas = herramientas
        for canal in anteriores - herramientas:
            if (canal in self.equivocadas
                and (self.validas is None or canal not in self.validas)
                and canal not in (self.herr, self.objetivo)):
                self.equivocadas.discard(canal)
                self._pintar(canal, COLOR_APAGADO)
        for canal in herramientas:
            if canal == self.herr or canal == self.objetivo:
                estaba_intrusa = canal in self.equivocadas
                self.equivocadas.discard(canal)
                if estaba_intrusa:
                    if canal == self.herr:
                        self._pintar_herramienta()
                    else:
                        color = (self._color_en_uso() if canal in self.fuera
                                 else self._color_objetivo())
                        self._pintar(canal, color)
                continue
            if canal in self.fuera:
                if canal not in self.equivocadas:
                    resultado = "equivocada" if self.objetivo is not None else "sin_objetivo"
                    self._avisar(canal, True, resultado)
                    self.equivocadas.add(canal)
                    self._pintar(canal, self._color_error())
            elif canal in self.equivocadas:
                self.equivocadas.discard(canal)
                self._pintar(canal, COLOR_APAGADO)
        if not self.equivocadas:
            self._parar_zumbido()
        return cambiado

    def configurar_brillo(self, cfg):
        """Aplica el brillo por color que manda el servidor (Admin -> Pick-to-Light).

        Cada clave que falte o venga invalida se deja como ya estuviera en
        self.brillo, no al valor de BRILLO_DEFECTO: una placa que ya tenia
        ajustado el rojo no lo pierde porque el servidor solo mande el verde.

        Nunca lanza: una configuracion rara del servidor no puede dejar sin
        pick-to-light a un puesto que funcionaba. Devuelve True si algo ha
        cambiado; si cambia y hay tira fisica, repinta al instante para que el
        objetivo o las gavetas equivocadas en curso se vean con el brillo
        nuevo sin esperar al siguiente evento.
        """
        try:
            nuevo = dict(self.brillo)
            for clave in ("objetivo", "en_uso", "error"):
                if clave not in cfg:
                    continue
                try:
                    valor = int(cfg.get(clave))
                except (TypeError, ValueError):
                    continue
                if 0 <= valor <= BRILLO_MAX:
                    nuevo[clave] = valor
        except Exception as e:
            print("Gavetas: configuracion de brillo no valida:", e)
            return False

        if nuevo == self.brillo:
            return False

        self.brillo = nuevo
        print("Gavetas: brillo objetivo=%d en_uso=%d error=%d" % (
            self.brillo["objetivo"], self.brillo["en_uso"], self.brillo["error"]))

        if self.tira is not None:
            self._repintar()
        return True

    def marcar_espera_devolucion(self, activo):
        """Aplica el aviso de "toca devolver la gaveta" que manda el servidor.

        Lo pone la pantalla del carro cuando el operario termina el terminal
        en curso (ver /api/pick-to-light/devolucion/iniciar en
        pick_to_light.py); mientras este activo y el objetivo siga fuera,
        _atender_parpadeo lo hace parpadear en azul en vez de dejarlo fijo.

        Nunca lanza. Devuelve True si el valor ha cambiado respecto al que ya
        habia; no repinta aqui -- _atender_parpadeo corre en cada vuelta del
        bucle principal y ya se encarga de la luz.
        """
        try:
            activo = bool(activo)
        except Exception:
            return False
        if activo == self.esperando_devolucion:
            return False
        self.esperando_devolucion = activo
        return True

    def marcar_parpadeo(self, activo):
        """Aplica "parpadea en verde" (cogela ya) o "verde fijo" a la orden en curso.

        Nunca lanza. Devuelve True si ha cambiado. Al volver a fijo repinta el
        objetivo: si se apago justo en la fase oscura del parpadeo, se quedaria
        sin luz hasta la proxima orden.
        """
        activo = bool(activo)
        if activo == self.parpadeo:
            return False
        self.parpadeo = activo
        if (not activo and self.objetivo is not None and self.objetivo not in self.fuera
                and not self.esperando_devolucion):
            self._pintar(self.objetivo, self._color_objetivo())
        return True

    def marcar_herramienta(self, cfg):
        """Aplica la herramienta en uso / a devolver que manda el servidor.

        'cfg' es {'led': n, 'modo': 'en_uso'|'devolver'} o None/{} para quitar
        la luz. Nunca lanza. Devuelve True si algo ha cambiado.
        """
        try:
            led = int(cfg.get("led")) if cfg else None
        except Exception:
            led = None
        if not led or not 1 <= led <= self.n_gavetas:
            if self.herr is None:
                return False
            self._pintar(self.herr, COLOR_APAGADO)
            self.herr = None
            self.herr_modo = None
            self.herr_devuelta = False
            return True
        modo = "devolver" if cfg.get("modo") == "devolver" else "en_uso"
        if led == self.herr and modo == self.herr_modo:
            return False
        if self.herr is not None and led != self.herr:
            self._pintar(self.herr, COLOR_APAGADO)
        self.herr = led
        self.herr_modo = modo
        if modo != "devolver":
            self.herr_devuelta = False
        if modo == "devolver" and led not in self.fuera:
            # Ya estaba dentro cuando se pidio devolverla: nada que esperar.
            self._confirmar_herramienta_devuelta()
        else:
            self._pintar_herramienta()
        return True

    def _pintar_herramienta(self):
        if self.herr is None or self.herr == self.objetivo:
            return
        if self.herr_modo == "devolver":
            self._pintar(self.herr, self._color_objetivo() if self.herr_devuelta
                     else self._color_en_uso())
        else:
            self._pintar(self.herr, self._color_en_uso())

    def _confirmar_herramienta_devuelta(self):
        self.herr_devuelta = True
        # Verde fijo como al devolver una gaveta; el servidor la quita despues.
        self._pintar(self.herr, self._color_objetivo())
        self._lanzar(PATRON_DEVUELTA)
        self._avisar(self.herr, False, "herramienta_devuelta")

    def _indices(self, gaveta):
        """Rango de indices de pixel de la tira que representan esa gaveta.

        Con leds_por_gaveta=1 es exactamente gaveta-1 de siempre; con mas de
        1 son varios pixels seguidos. Toda la logica de arriba (que gaveta es
        el objetivo, cual esta equivocada...) sigue hablando en gavetas, no
        en pixels: esto es lo unico que traduce de un lenguaje al otro.
        """
        base = (gaveta - 1) * self.leds_por_gaveta
        return range(base, base + self.leds_por_gaveta)

    def _color_objetivo(self):
        return (0, self.brillo['objetivo'], 0)

    def _color_en_uso(self):
        return (0, 0, self.brillo['en_uso'])

    def _color_error(self):
        return (self.brillo['error'], 0, 0)

    def _pintar(self, gaveta, color):
        if self.tira is None or not 1 <= gaveta <= self.n_gavetas:
            return
        for i in self._indices(gaveta):
            self.tira[i] = color
        self.tira.write()

    def _apagar_tira(self):
        # La tira entera, no n_gavetas * leds_por_gaveta: el modo aprender
        # puede haberla alargado (ver _alargar_tira) y lo de mas alla del
        # total se quedaria encendido.
        if self.tira is None:
            return
        for i in range(len(self.tira)):
            self.tira[i] = COLOR_APAGADO
        self.tira.write()

    def _alargar_tira(self, gavetas):
        """Tira de al menos 'gavetas' huecos, para el modo aprender.

        Al aprender un bloque nuevo, los LEDs que se van a configurar aun no
        cuentan en n_gavetas. Una tira mas larga que la fisica no hace dano:
        los datos de mas se pierden al final del cable.
        """
        necesarios = gavetas * self.leds_por_gaveta
        if self.tira is not None and len(self.tira) >= necesarios:
            return True
        if self.tira is None or self._led_pin is None or neopixel is None:
            return False
        try:
            self.tira = neopixel.NeoPixel(self._led_pin, necesarios)
        except Exception as e:
            print("Gavetas: no se pudo alargar la tira:", e)
            return False
        return True

    def _repintar(self):
        """Vuelve a pintar el estado actual tras recrear la tira (configurar_leds).

        No hace mas que releer lo que ya sabia el objeto: no cambia ni
        objetivo, ni equivocadas, ni nada de logica, solo la salida fisica.
        """
        self._apagar_tira()
        if self.objetivo:
            color = self._color_en_uso() if self.objetivo in self.fuera else self._color_objetivo()
            self._pintar(self.objetivo, color)
        for gaveta in self.equivocadas:
            self._pintar(gaveta, self._color_error())
        self._pintar_herramienta()

    def configurar_leds(self, n):
        """Aplica los LEDs fisicos por gaveta que manda el servidor.

        Recrea el objeto NeoPixel con la longitud nueva (n_gavetas * n),
        reutilizando el mismo pin, y repinta el estado actual encima. Nunca
        lanza: una configuracion rara del servidor no puede dejar sin
        pick-to-light a un puesto que funcionaba. Devuelve True si algo ha
        cambiado.
        """
        try:
            n = int(n)
        except (TypeError, ValueError):
            print("Gavetas: leds_por_gaveta no valido:", n)
            return False
        if not 1 <= n <= LEDS_POR_GAVETA_MAX:
            print("Gavetas: leds_por_gaveta fuera de rango:", n)
            return False
        if n == self.leds_por_gaveta:
            return False

        if self.tira is None or self._led_pin is None or neopixel is None:
            # Sin tira fisica no hay nada que recrear, pero el valor se
            # guarda igual para que estado() refleje lo que Admin ha pedido.
            self.leds_por_gaveta = n
            return True

        try:
            nueva_tira = neopixel.NeoPixel(self._led_pin, self.n_gavetas * n)
        except Exception as e:
            print("Gavetas: no se pudo recrear la tira con leds_por_gaveta=%d:" % n, e)
            return False

        self.leds_por_gaveta = n
        self.tira = nueva_tira
        print("Gavetas: leds_por_gaveta=%d (%d pixels)" % (n, self.n_gavetas * n))
        self._repintar()
        return True

    # ── Ordenes que llegan del servidor ─────────────────────────────────────

    def encender(self, gaveta, terminal="", validas=None):
        """Marca una gaveta como objetivo y la pone en verde.

        'validas' es la lista de LEDs con un terminal de verdad detras en
        este puesto, segun el servidor; None deja la lista que ya hubiera
        (no todos los caminos que llaman a encender la conocen). El objetivo
        siempre cuenta como valida, aunque el servidor no la incluyera.
        """
        if not 1 <= gaveta <= self.n_gavetas:
            return False, "La gaveta %d no existe (esta placa tiene %d)" % (
                gaveta, self.n_gavetas)
        if self.tira is None:
            # Los expansores responden pero no hay tira WS2813 (o falta el
            # modulo neopixel): sin luz fisica no se puede decir "ok". Nada
            # de estado se toca, para no dejar el objeto a medias.
            return False, "Tira de LEDs no conectada"
        self.apagar()
        self.objetivo = gaveta
        self.terminal = terminal or ""
        if validas is not None:
            self.validas = set(validas)
            if gaveta not in self.validas:
                self.validas.add(gaveta)
                self._extra_valida = gaveta
        self.recogida = False
        self.fuera = self._leer_micros()
        # Al empezar un terminal, TODAS las demas gavetas del puesto tienen
        # que estar en su sitio. Una que ya estaba fuera es tan intrusa como
        # una que se saque despues: alguien se la ha llevado y el operario de
        # este puesto se quedaria sin ella a mitad del engaste. Un canal sin
        # gaveta configurada (sin microinterruptor cableado, o un hueco
        # vacio del armario) no cuenta: es ruido del expansor, no un robo.
        for otra in self.fuera:
            if (otra != gaveta and otra != self.herr
                    and self._es_gaveta_real(otra)):
                self.equivocadas.add(otra)
                self._avisar(otra, True, "equivocada")
        self._pintar(gaveta, self._color_en_uso() if gaveta in self.fuera else self._color_objetivo())
        if gaveta in self.fuera:
            self.recogida = True
        return True, ""

    def _es_gaveta_real(self, gaveta):
        """True si este canal tiene una gaveta configurada en este puesto.

        Sin lista (self.validas is None) no se restringe nada: es como se
        comportaba siempre, para una placa recien arrancada o un servidor
        viejo que aun no manda la lista.
        """
        return (self.validas is None or gaveta in self.validas
                or gaveta in self.herramientas)

    def apagar(self):
        """Todo apagado y sin objetivo: la placa vuelve a estar en reposo."""
        self.objetivo = None
        self.terminal = ""
        self.recogida = False
        self.parpadeo = False
        if self._extra_valida is not None and self.validas is not None:
            self.validas.discard(self._extra_valida)
        self._extra_valida = None
        self.equivocadas.clear()
        self._parar_zumbido()
        self._apagar_tira()
        # La herramienta de la maquina no es parte de la orden: sigue encendida.
        self._pintar_herramienta()

    def estado(self):
        return {
            "expansores": len(self.expansores),
            "gavetas": self.n_gavetas,
            "objetivo": self.objetivo,
            "terminal": self.terminal,
            "recogida": self.recogida,
            "esperando_devolucion": self.esperando_devolucion,
            "parpadeo": self.parpadeo,
            "herramienta": self.herr,
            "herramienta_modo": self.herr_modo,
            "herramienta_devuelta": self.herr_devuelta,
            "equivocadas": sorted(self.equivocadas),
            "fuera": sorted(self.fuera),
            "validas": sorted(self.validas) if self.validas is not None else None,
            "canales_error": sorted(self.canales_error),
            # Lo que la placa tiene aplicado DE VERDAD ahora mismo: Admin lo
            # enseña para no tener que fiarse de lo guardado en el servidor.
            "invertir": self.invertir,
            "ignorar": sorted(self.ignorar),
            "invertidos": sorted(self.invertidos),
            "leds_por_gaveta": self.leds_por_gaveta,
            "bloques": self.bloques,
            "direcciones": [exp.direccion for exp in self.expansores],
            "brillo": self.brillo,
            "http": self._servidor is not None,
        }

    # ── Zumbador (sin bloquear el bucle) ────────────────────────────────────

    def _parar_zumbido(self):
        self._zumbido_hasta_ms = 0
        self._zumbido_encendido = False
        self._patron = None
        self._patron_paso = 0
        self._patron_hasta_ms = 0
        self._parpadeo_hasta_ms = 0
        self._parpadeo_encendido = True
        self._callar()

    # ── Avisos cortos (sin bloquear) ────────────────────────────────────────

    def _sonar(self, nota):
        """Enciende el zumbador en esa nota, si el puente sabe de notas."""
        try:
            en_nota = getattr(self.buzzer, "nota", None)
            if en_nota is not None:
                en_nota(nota)
            else:
                self.buzzer.on()
        except Exception:
            pass

    def _callar(self):
        try:
            self.buzzer.off()
        except Exception:
            pass

    def _lanzar(self, patron):
        """Arranca un aviso. Aqui no suena nada todavia: lo va sacando
        _atender_zumbador desde el bucle principal, porque en este fichero
        NADA bloquea (el mismo bucle esta leyendo tarjetas)."""
        self._patron = patron
        self._patron_paso = 0
        self._patron_hasta_ms = 0

    def _atender_patron(self, ahora):
        """Avanza el aviso en curso. True mientras siga sonando."""
        if self._patron is None:
            return False
        if self._patron_hasta_ms and time.ticks_diff(ahora, self._patron_hasta_ms) < 0:
            return True
        if self._patron_paso >= len(self._patron):
            self._patron = None
            self._callar()
            return False
        nota, ms = self._patron[self._patron_paso]
        self._patron_paso += 1
        self._patron_hasta_ms = time.ticks_add(ahora, ms)
        if nota:
            self._sonar(nota)
        else:
            self._callar()
        return True

    def _iniciar_prueba(self):
        """Entra en modo prueba: pausa la logica normal para verificar el cableado."""
        self.objetivo = None
        self.recogida = False
        self.equivocadas.clear()
        self._parar_zumbido()
        self._en_prueba = True
        self._prueba_desde_ms = time.ticks_ms()

    def _finalizar_prueba(self):
        self._en_prueba = False

    def ejecutar_test(self, datos):
        """Ejecuta un comando de prueba de cableado. None si no lo era.

        Publico a proposito: los mismos comandos llegan por dos caminos. En la
        red de planta el servidor los empuja al puerto 80; desde
        PythonAnywhere no puede (la placa esta en una IP privada) y los recoge
        el sondeo de main. La logica tiene que ser la misma por los dos lados.
        """
        test_led = datos.get("test_led")
        if test_led is not None:
            try:
                test_led = int(test_led)
            except (TypeError, ValueError):
                return {"ok": False, "error": "test_led no es un numero"}
            color = _color(datos.get("color"), (180, 180, 180))
            self._iniciar_prueba()
            if self.tira is None:
                return {"ok": False, "error": "Sin tira LED", "estado": self.estado()}
            if not 1 <= test_led <= self.n_gavetas:
                return {"ok": False,
                        "error": "LED %d fuera de rango (1-%d)" % (test_led, self.n_gavetas),
                        "estado": self.estado()}
            for i in range(len(self.tira)):
                self.tira[i] = COLOR_APAGADO
            for i in self._indices(test_led):
                self.tira[i] = color
            self.tira.write()
            return {"ok": True, "test_led": test_led, "color": list(color),
                    "estado": self.estado()}

        if datos.get("test_todos"):
            color = _color(datos.get("color"), (60, 60, 60))
            self._iniciar_prueba()
            if self.tira:
                for i in range(len(self.tira)):
                    self.tira[i] = color
                self.tira.write()
            return {"ok": True, "gavetas": self.n_gavetas, "color": list(color),
                    "estado": self.estado()}

        if datos.get("test_micros"):
            if self._en_prueba:
                # Sigue habiendo alguien mirando: no cuenta para la caducidad
                # de seguridad (ver TEST_TIMEOUT_MS / _atender_timeout_prueba).
                self._prueba_desde_ms = time.ticks_ms()
            leidas = self._leer_micros()
            puestas = sorted(g for g in range(1, self.n_gavetas + 1)
                            if g not in leidas and g not in self.canales_error
                            and g not in self.ignorar)
            return {"ok": True, "fuera": sorted(leidas), "puestas": puestas,
                    "canales_error": sorted(self.canales_error),
                    "ignorados": sorted(self.ignorar), "invertir": self.invertir,
                    "total": self.n_gavetas, "estado": self.estado()}

        if datos.get("test_entradas"):
            return self._test_entradas(datos)

        if datos.get("test_fin"):
            self._finalizar_prueba()
            self.apagar()
            return {"ok": True, "estado": self.estado()}

        return None

    def _test_entradas(self, datos):
        """Modo aprender: entradas en crudo de cada multiplexor y, si se pide,
        un LED encendido por su posicion en la tira.

        Admin enciende el LED, el operario saca su gaveta y Admin mira que
        entrada ha cambiado. Por eso las entradas van SIN mapa ni ignorados
        ni polaridad: lo que se esta averiguando es justo el mapa. 'pixel'
        va por posicion en la tira y no por gaveta configurada, porque el
        bloque que se aprende todavia no tiene sus LEDs contados.
        """
        pixel = datos.get("pixel")
        if pixel is None:
            if self._en_prueba:
                self._prueba_desde_ms = time.ticks_ms()
        else:
            try:
                pixel = int(pixel)
            except (TypeError, ValueError):
                return {"ok": False, "error": "pixel no es un numero"}
            self._iniciar_prueba()
            maximo = BLOQUES_MAX * mcp23017.CANALES
            if not 1 <= pixel <= maximo:
                return {"ok": False, "error": "LED %d fuera de rango (1-%d)" % (pixel, maximo)}
            if self.tira is None:
                return {"ok": False, "error": "Sin tira LED"}
            if not self._alargar_tira(pixel):
                return {"ok": False, "error": "La tira no llega al LED %d" % pixel}
            color = _color(datos.get("color"), (180, 180, 180))
            for i in range(len(self.tira)):
                self.tira[i] = COLOR_APAGADO
            base = (pixel - 1) * self.leds_por_gaveta
            for i in range(base, base + self.leds_por_gaveta):
                self.tira[i] = color
            self.tira.write()

        entradas = []
        for exp in self.expansores:
            try:
                bits = exp.leer()
            except Exception:
                bits = None
            entradas.append({"dir": exp.direccion, "bits": bits})
        return {"ok": True, "entradas": entradas, "pixel": pixel}

    def _atender_zumbador(self, ahora):
        # El aviso corto de confirmacion manda sobre el zumbido de error: si
        # suenan a la vez, lo que el operario necesita oir es el "correcta".
        if self._atender_patron(ahora):
            return

        # En reposo (sin objetivo) las gavetas equivocadas siguen parpadeando
        # en rojo (ver _atender_parpadeo), pero el zumbador se queda callado:
        # alguien reponiendo el armario no tiene por que oir la alarma de
        # gaveta robada, que es para cuando hay un engaste en curso de verdad.
        if not self.equivocadas or self.objetivo is None:
            if self._zumbido_encendido:
                self._zumbido_encendido = False
                self._callar()
            return

        if time.ticks_diff(ahora, self._zumbido_hasta_ms) < 0:
            return
        self._zumbido_encendido = not self._zumbido_encendido
        if self._zumbido_encendido:
            self._sonar(NOTA_ALARMA)
            self._zumbido_hasta_ms = time.ticks_add(ahora, ZUMBIDO_ON_MS)
        else:
            self._callar()
            self._zumbido_hasta_ms = time.ticks_add(ahora, ZUMBIDO_OFF_MS)

    # ── Micro-interruptores ─────────────────────────────────────────────────

    def _pendiente_devolver(self):
        """True mientras falte por devolver la gaveta del terminal o la herramienta."""
        herramienta = (self.herr is not None and self.herr_modo == "devolver"
                       and not self.herr_devuelta)
        gaveta = (self.esperando_devolucion and self.objetivo is not None
                  and self.objetivo in self.fuera)
        return herramienta or gaveta

    def _atender_aviso_devolucion(self, ahora):
        """Pitidito periodico mientras falte algo por devolver (sin bloquear).

        Un LED que parpadea no basta si el operario ya se ha ido a otra cosa:
        el aviso sonoro es lo que le hace volver. No pisa un aviso en curso.
        """
        if self._en_prueba or not self._pendiente_devolver():
            return
        if time.ticks_diff(ahora, self._aviso_hasta_ms) < 0:
            return
        self._aviso_hasta_ms = time.ticks_add(ahora, AVISO_DEVOLUCION_MS)
        if self._patron is None:
            self._lanzar(PATRON_AVISO)

    def _atender_parpadeo(self, ahora):
        """Dos parpadeos independientes, sincronizados por el mismo reloj:

        - El rojo de las gavetas robadas (self.equivocadas): un fijo se deja
          de mirar.
        - El azul del objetivo mientras se espera que lo devuelvan
          (self.esperando_devolucion) y siga fuera: avisa de "toca devolver
          esto ya" sin necesidad de que nadie mire la pantalla.
        - El verde del objetivo mientras siga dentro y el servidor haya pedido
          "cogela ya" (self.parpadeo): fijo es "es esta", parpadeando es "ahora".

        Los dos pueden coexistir. Se agrupan los cambios de pixel y se llama a
        self.tira.write() UNA sola vez por vuelta, no una por cada aviso.
        """
        espera_objetivo = (self.esperando_devolucion and self.objetivo is not None
                            and self.objetivo in self.fuera)
        coge_objetivo = (self.parpadeo and self.objetivo is not None
                         and self.objetivo not in self.fuera)
        herr_azul = (self.herr is not None and self.herr_modo == "devolver"
                     and not self.herr_devuelta and self.herr != self.objetivo)
        if self.tira is None or (not self.equivocadas and not espera_objetivo
                                 and not coge_objetivo and not herr_azul):
            return
        if time.ticks_diff(ahora, self._parpadeo_hasta_ms) < 0:
            return
        self._parpadeo_hasta_ms = time.ticks_add(ahora, PARPADEO_MS)
        self._parpadeo_encendido = not self._parpadeo_encendido

        color_error = self._color_error() if self._parpadeo_encendido else COLOR_APAGADO
        for gaveta in self.equivocadas:
            if 1 <= gaveta <= self.n_gavetas:
                for i in self._indices(gaveta):
                    self.tira[i] = color_error

        if espera_objetivo:
            color_objetivo = self._color_en_uso() if self._parpadeo_encendido else COLOR_APAGADO
            for i in self._indices(self.objetivo):
                self.tira[i] = color_objetivo

        if coge_objetivo:
            color_objetivo = self._color_objetivo() if self._parpadeo_encendido else COLOR_APAGADO
            for i in self._indices(self.objetivo):
                self.tira[i] = color_objetivo

        if herr_azul:
            color_herr = self._color_en_uso() if self._parpadeo_encendido else COLOR_APAGADO
            for i in self._indices(self.herr):
                self.tira[i] = color_herr

        self.tira.write()

    def _atender_micros(self, ahora):
        if time.ticks_diff(ahora, self._ultima_lectura_ms) < INTERVALO_MICROS_MS:
            return
        self._ultima_lectura_ms = ahora

        leidas = self._leer_micros()

        for gaveta in self.canales_error:
            self._cambio_pendiente.pop(gaveta, None)

        # Antirrebote: un cambio solo cuenta si se mantiene ANTIRREBOTE_MS.
        for gaveta in set(leidas) ^ set(self.fuera):
            if gaveta in self.canales_error:
                continue
            desde = self._cambio_pendiente.get(gaveta)
            if desde is None:
                self._cambio_pendiente[gaveta] = ahora
            elif time.ticks_diff(ahora, desde) >= ANTIRREBOTE_MS:
                del self._cambio_pendiente[gaveta]
                self._aplicar_cambio(gaveta, gaveta in leidas)
        # Un cambio que se deshizo solo (rebote) deja de estar pendiente
        for gaveta in list(self._cambio_pendiente):
            if (gaveta in leidas) == (gaveta in self.fuera):
                del self._cambio_pendiente[gaveta]

    def _aplicar_cambio(self, gaveta, ahora_fuera):
        if ahora_fuera:
            self.fuera.add(gaveta)
        else:
            self.fuera.discard(gaveta)

        if self._en_prueba:
            # En modo prueba solo se actualiza el estado; sin luces ni zumbido.
            return

        if gaveta == self.herr and gaveta != self.objetivo:
            # La herramienta de la maquina: sacarla/ponerla es normal, solo
            # cuenta cuando se pidio devolverla y ya esta dentro.
            if (not ahora_fuera and self.herr_modo == "devolver"
                    and not self.herr_devuelta):
                self._confirmar_herramienta_devuelta()
            return

        if gaveta == self.objetivo:
            if ahora_fuera:
                self.recogida = True
                # Si se habia marcado como "devuelta antes de tiempo" (rojo +
                # zumbador), sacarla de nuevo es corregir el error: se quita
                # de las equivocadas y, si no queda ninguna otra, se calla.
                self.equivocadas.discard(gaveta)
                if not self.equivocadas:
                    self._parar_zumbido()
                self._pintar(gaveta, self._color_en_uso())
                self._lanzar(PATRON_COGIDA)
                self._avisar(gaveta, True, "ok")
            elif self.esperando_devolucion:
                # La pantalla ya estaba pidiendo la devolucion (parpadeo azul
                # en curso): el verde fijo es la confirmacion.
                self.esperando_devolucion = False
                self._pintar(gaveta, self._color_objetivo())
                self._lanzar(PATRON_DEVUELTA)
                self._avisar(gaveta, False, "devuelta")
            else:
                # La han devuelto ANTES de que nadie lo pidiera, a media
                # faena: eso no es una devolucion valida, es un error como
                # cualquier otra gaveta equivocada -- rojo parpadeando y
                # zumbador (hay engaste en curso: self.objetivo es esta misma
                # gaveta). 'recogida' vuelve a False para que, si la sacan de
                # nuevo, cuente como una recogida de verdad con su sonido.
                self.recogida = False
                self.equivocadas.add(gaveta)
                self._pintar(gaveta, self._color_error())
                self._avisar(gaveta, False, "devuelta_temprana")
            return

        if not self._es_gaveta_real(gaveta):
            # Canal sin gaveta configurada en este puesto: sin microinterruptor
            # cableado o un hueco vacio del armario. Es ruido del expansor, no
            # una gaveta robada, y no debe avisar ni sonar por ella.
            return

        # Cualquier gaveta que no sea el objetivo se vigila SIEMPRE, haya o no
        # un engaste en curso en este puesto: en reposo se avisa igual al
        # servidor y parpadea en rojo (ver _atender_parpadeo), solo que sin
        # objetivo no hay "acierto/error" que distinguir y el zumbador se
        # queda callado (ver _atender_zumbador) -- alguien reponiendo o un
        # cajon abierto no tiene por que oir la alarma de robo.
        resultado = "equivocada" if self.objetivo is not None else "sin_objetivo"
        if ahora_fuera:
            self.equivocadas.add(gaveta)
            self._pintar(gaveta, self._color_error())
            self._avisar(gaveta, True, resultado)
        else:
            self.equivocadas.discard(gaveta)
            self._pintar(gaveta, COLOR_APAGADO)
            if not self.equivocadas:
                self._parar_zumbido()
            resultado = "corregida" if self.objetivo is not None else "sin_objetivo"
            self._avisar(gaveta, False, resultado)

    def _avisar(self, gaveta, fuera, resultado):
        """Cuenta al servidor lo que ha pasado. Si no llega, da igual: las
        luces y el zumbador ya han hecho su trabajo sin depender de la red."""
        if http_client is None or backend_cfg is None:
            return
        try:
            http_client.post_json(
                backend_cfg.BACKEND_HOST, EVENTO_PATH,
                # 'http' dice si el puerto 80 llego a abrirse. Sin este dato,
                # una placa que detecta las gavetas pero no puede escuchar se
                # ve identica a una sana desde Admin, y el unico sintoma es un
                # ConnectionRefusedError en el panel de pruebas.
                {"device_id": self.device_id, "led": gaveta,
                 "fuera": fuera, "resultado": resultado,
                 "gavetas": self.n_gavetas, "expansores": len(self.expansores),
                 "http": self._servidor is not None, "en_prueba": self._en_prueba},
                port=backend_cfg.BACKEND_PORT,
                use_ssl=backend_cfg.BACKEND_USE_SSL,
                timeout=TIMEOUT_AVISO_S)
        except Exception as e:
            print("Gavetas: aviso al servidor fallido:", e)

    # ── Servidor HTTP (el PC empuja la orden, no se sondea) ─────────────────

    def _abrir_servidor(self):
        """Socket de escucha del puerto 80, o None si no se pudo abrir.

        La direccion se resuelve con getaddrinfo igual que en el resto del
        codigo que habla por red (http_client.py, lector_puesto.py): en
        MicroPython bind() espera el formato que devuelve getaddrinfo, y la
        tupla cruda ("0.0.0.0", 80) no es equivalente en todos los puertos.
        Cuando falla, falla en silencio y el puerto queda cerrado: la placa
        sigue leyendo tarjetas y encendiendo gavetas, pero nadie puede
        empujarle una orden y el PC solo ve un ConnectionRefusedError.

        El socket se cierra si algo peta a medias. Sin eso cada reintento
        dejaria un descriptor colgado hasta agotarlos.
        """
        s = None
        try:
            direccion = socket.getaddrinfo(
                "0.0.0.0", PUERTO_HTTP, 0, socket.SOCK_STREAM)[0][-1]
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(direccion)
            s.listen(2)   # dos peticiones pegadas no se pisan
            s.settimeout(0)     # accept() no bloquea: si no hay nadie, error
            print("Gavetas: puerto %d escuchando" % PUERTO_HTTP)
            return s
        except Exception as e:
            print("Gavetas: no se pudo abrir el puerto %d:" % PUERTO_HTTP, e)
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
            return None

    def _atender_http(self, ahora):
        if self._servidor is None:
            # Reintento espaciado. Al arrancar, la red puede no estar lista
            # todavia; sin el freno se abriria un socket nuevo por vuelta del
            # bucle (milisegundos) y se agotarian los descriptores.
            if time.ticks_diff(ahora, self._reintento_servidor_ms) < 0:
                return
            self._reintento_servidor_ms = time.ticks_add(ahora, REINTENTO_SERVIDOR_MS)
            self._servidor = self._abrir_servidor()
            if self._servidor is None:
                return
        try:
            cliente, _ = self._servidor.accept()
        except Exception:
            return      # nadie llamando, que es el caso normal
        try:
            cliente.settimeout(TIMEOUT_PETICION_S)
            respuesta = self._responder(self._leer_cuerpo(cliente))
            cuerpo = _json_bytes(respuesta)
            cliente.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                          b"Connection: close\r\nContent-Length: %d\r\n\r\n" % len(cuerpo))
            cliente.write(cuerpo)
        except Exception as e:
            print("Gavetas: peticion HTTP fallida:", e)
        finally:
            try:
                cliente.close()
            except Exception:
                pass

    def _leer_cuerpo(self, cliente):
        """Cuerpo del POST, leyendo la cabecera LINEA A LINEA.

        Antes esto era un read(1024) de golpe, y ahi estaba el fallo que hacia
        que la gaveta se encendiera y aun asi el PC dijera "la placa no
        responde": la peticion son unos 120 bytes y el cliente no cierra su
        lado (esta esperando la respuesta), asi que pedir 1024 se quedaba
        esperando bytes que no iban a llegar nunca. Solo salia de ahi al
        agotar el timeout, un segundo despues, cuando el PC ya habia desistido
        -- pero para entonces el LED ya se habia encendido.

        readline() vuelve en cuanto ve el fin de linea, y Content-Length dice
        exactamente cuanto cuerpo queda: ni una espera de mas.
        """
        longitud = 0
        while True:
            linea = cliente.readline()
            if not linea or linea == b"\r\n" or linea == b"\n":
                break
            if linea[:15].lower() == b"content-length:":
                try:
                    longitud = int(linea.split(b":", 1)[1].strip())
                except Exception:
                    longitud = 0
        if longitud <= 0:
            return b""      # un GET sin cuerpo: sirve para consultar el estado
        return cliente.read(min(longitud, MAX_CUERPO)) or b""

    def _responder(self, cuerpo):
        datos = _json_carga(cuerpo)

        # La configuracion de micros, de leds_por_gaveta y de brillo puede
        # venir sola (Admin acaba de guardarla y el servidor la empuja al
        # puerto 80) o acompañando a cualquier otra orden: se aplica antes que
        # nada y se sigue.
        micros_cfg = datos.get("micros_config")
        if isinstance(micros_cfg, dict):
            self.configurar_micros(micros_cfg)

        leds_cfg = datos.get("leds_config")
        if leds_cfg is not None:
            self.configurar_leds(leds_cfg)

        brillo_cfg = datos.get("brillo_config")
        if isinstance(brillo_cfg, dict):
            self.configurar_brillo(brillo_cfg)

        if ((isinstance(micros_cfg, dict) or leds_cfg is not None
                or isinstance(brillo_cfg, dict)) and not _trae_orden(datos)):
            return {"ok": True, "estado": self.estado()}

        if "herramienta" in datos and not _trae_orden(datos):
            self.marcar_herramienta(datos.get("herramienta"))
            return {"ok": True, "estado": self.estado()}

        if datos.get("parpadeo") is not None and not _trae_orden(datos):
            self.marcar_parpadeo(datos.get("parpadeo"))
            return {"ok": True, "estado": self.estado()}

        if datos.get("apagar"):
            self.apagar()
            return {"ok": True, "estado": self.estado()}

        respuesta = self.ejecutar_test(datos)
        if respuesta is not None:
            return respuesta

        led = datos.get("led")
        if led is None:
            return {"ok": True, "estado": self.estado()}
        try:
            led = int(led)
        except (TypeError, ValueError):
            return {"ok": False, "error": "led no es un numero"}

        ok, motivo = self.encender(led, datos.get("terminal") or "", datos.get("validas"))
        if ok and datos.get("parpadeo") is not None:
            self.marcar_parpadeo(datos.get("parpadeo"))
        return {"ok": ok, "error": motivo, "estado": self.estado()}

    def _atender_timeout_prueba(self, ahora):
        """Saca sola del modo prueba si nadie manda un comando en TEST_TIMEOUT_MS.

        Sin esto, cerrar la pestaña de Admin a medias de una prueba de
        cableado (o un corte de wifi) dejaria la placa atrapada en modo
        prueba, con un LED encendido, hasta la proxima visita al armario.
        """
        if not self._en_prueba:
            return
        if time.ticks_diff(ahora, self._prueba_desde_ms) < TEST_TIMEOUT_MS:
            return
        print("Gavetas: modo prueba caducado sin actividad, volviendo a normal")
        self._finalizar_prueba()
        self.apagar()

    # ── Bucle ───────────────────────────────────────────────────────────────

    def actualizar(self):
        """Se llama desde el bucle principal, junto al sondeo del lector."""
        ahora = time.ticks_ms()
        self._atender_http(ahora)
        self._atender_micros(ahora)
        self._atender_zumbador(ahora)
        self._atender_parpadeo(ahora)
        self._atender_aviso_devolucion(ahora)
        self._atender_timeout_prueba(ahora)


_CLAVES_ORDEN = ("apagar", "led", "test_led", "test_todos", "test_micros",
                 "test_entradas", "test_fin")


def _trae_orden(datos):
    """True si el JSON pide algo mas que cambiar la configuracion de micros."""
    for clave in _CLAVES_ORDEN:
        if datos.get(clave) is not None:
            return True
    return False


def _color(crudo, por_defecto):
    """Terna RGB de lo que venga en el JSON, o el color por defecto."""
    try:
        return tuple(int(c) for c in (crudo or por_defecto)[:3])
    except Exception:
        return por_defecto


def _json_bytes(obj):
    import json
    return json.dumps(obj).encode("utf-8")


def _json_carga(datos):
    import json
    try:
        return json.loads(datos) or {}
    except Exception:
        return {}


def crear(cfg, buzzer, device_id):
    """Monta el pick-to-light si hay hardware; devuelve None si no lo hay.

    No lanza nunca: una placa con el bus mal soldado tiene que seguir leyendo
    tarjetas, que es su trabajo principal.
    """
    try:
        sda = Pin(getattr(cfg, "GAVETAS_SDA_PIN", SDA_PIN_DEF), Pin.OPEN_DRAIN, Pin.PULL_UP)
        scl = Pin(getattr(cfg, "GAVETAS_SCL_PIN", SCL_PIN_DEF), Pin.OPEN_DRAIN, Pin.PULL_UP)
        # Los pull-up internos (~45k) se piden aqui a proposito: con un solo
        # expansor y cables cortos evitan tener que soldar los externos de
        # 2,2k (que van en el propio lector, justo antes del DB9 -- ver
        # esp32/HARDWARE_LECTOR_PUESTO_GEN4.md).
        i2c = SoftI2C(scl=scl, sda=sda, freq=100000)
        expansores = mcp23017.detectar(i2c)
        if not expansores:
            print("Gavetas: sin expansores en el bus I2C, pick-to-light desactivado")
            return None

        tira = None
        led_pin = None
        if neopixel is not None:
            n = mcp23017.CANALES * len(expansores)
            led_pin = Pin(getattr(cfg, "GAVETAS_LED_PIN", LED_PIN_DEF))
            tira = neopixel.NeoPixel(led_pin, n)
        else:
            print("Gavetas: sin modulo neopixel, se vigilan los micros sin luces")

        gav = Gavetas(expansores, tira, buzzer, device_id, led_pin=led_pin)
        print("Gavetas: %d expansor(es), %d gavetas" % (len(expansores), gav.n_gavetas))
        return gav
    except Exception as e:
        print("Gavetas: no se pudo arrancar el pick-to-light:", e)
        return None
