"""El mini servidor HTTP de la placa de gavetas.

Es MicroPython, pero el troceo de la peticion es Python normal y se puede
ejecutar aqui con las dependencias de hardware simuladas. Merece la pena
porque este trozo ya fallo una vez de la peor manera: la gaveta se encendia y
aun asi el PC decia "la placa no responde", asi que ni el operario ni el log
apuntaban al sitio.
"""
import os
import sys
import types

import pytest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(BASE, 'esp32', 'lib')


@pytest.fixture(scope='module')
def gavetas():
    """Importa esp32/lib/gavetas.py con el hardware simulado."""
    machine = types.ModuleType('machine')
    machine.Pin = type('Pin', (), {'OUT': 1, 'IN': 0, '__init__': lambda s, *a, **k: None})
    machine.SoftI2C = type('SoftI2C', (), {'__init__': lambda s, *a, **k: None})
    mcp = types.ModuleType('mcp23017')
    mcp.CANALES = 16
    mcp.MCP23017 = type('MCP23017', (), {'__init__': lambda s, *a, **k: None})

    previos = {n: sys.modules.get(n) for n in ('machine', 'mcp23017', 'gavetas')}
    sys.modules['machine'] = machine
    sys.modules['mcp23017'] = mcp
    sys.path.insert(0, LIB)
    try:
        sys.modules.pop('gavetas', None)
        import gavetas as modulo
        # CPython no trae los ticks_* de MicroPython. Los tests que necesitan
        # un reloj controlable ya se montan el suyo con monkeypatch (y eso
        # revierte solo); esto es solo para que el resto -- que solo entra en
        # modo prueba sin mirar el tiempo -- no reviente por AttributeError.
        if not hasattr(modulo.time, 'ticks_ms'):
            compat = types.SimpleNamespace(
                ticks_ms=lambda: 0,
                ticks_diff=lambda a, b: a - b,
                ticks_add=lambda a, b: a + b,
            )
            modulo.time = compat
        yield modulo
    finally:
        sys.path.remove(LIB)
        for nombre, previo in previos.items():
            if previo is None:
                sys.modules.pop(nombre, None)
            else:
                sys.modules[nombre] = previo


class SocketFalso:
    """Socket que entrega la peticion y luego se queda callado, como el de verdad.

    La clave esta en `read`: el cliente NO cierra su lado mientras espera la
    respuesta, asi que pedir mas bytes de los que hay no devuelve b'' -- se
    queda esperando. Aqui eso es una excepcion, que es justo lo que en la placa
    era un timeout de un segundo.
    """
    def __init__(self, peticion):
        self._buffer = peticion

    def readline(self):
        corte = self._buffer.find(b'\n')
        if corte < 0:
            linea, self._buffer = self._buffer, b''
            return linea
        linea = self._buffer[:corte + 1]
        self._buffer = self._buffer[corte + 1:]
        return linea

    def read(self, n):
        if n > len(self._buffer):
            raise AssertionError(
                'pidio %d bytes y solo hay %d: en la placa esto se queda '
                'esperando hasta el timeout' % (n, len(self._buffer)))
        datos, self._buffer = self._buffer[:n], self._buffer[n:]
        return datos


def _peticion(cuerpo=b'', metodo=b'POST'):
    cabecera = (metodo + b' /gaveta HTTP/1.1\r\n'
                b'Host: 192.168.50.151\r\n'
                b'Content-Type: application/json\r\n')
    if cuerpo:
        cabecera += b'Content-Length: %d\r\n' % len(cuerpo)
    return cabecera + b'\r\n' + cuerpo


def _leer(gavetas, peticion):
    return gavetas.Gavetas._leer_cuerpo(None, SocketFalso(peticion))


def test_lee_el_cuerpo_sin_pedir_mas_bytes_de_los_que_hay(gavetas):
    """El fallo original: read(1024) para una peticion de 120 bytes."""
    assert _leer(gavetas, _peticion(b'{"led": 5}')) == b'{"led": 5}'


def test_un_get_sin_cuerpo_no_se_queda_esperando(gavetas):
    """Consultar el estado desde el navegador no puede colgar el bucle."""
    assert _leer(gavetas, _peticion(metodo=b'GET')) == b''


def test_una_cabecera_partida_en_varias_lineas_no_confunde_la_longitud(gavetas):
    cuerpo = b'{"apagar": true}'
    peticion = (b'POST /gaveta HTTP/1.1\r\nHost: x\r\n'
                b'User-Agent: Python-urllib/3.11\r\n'
                b'Content-Length: %d\r\nAccept: */*\r\n\r\n' % len(cuerpo)) + cuerpo
    assert _leer(gavetas, peticion) == cuerpo


def test_content_length_mentiroso_no_deja_leer_sin_limite(gavetas):
    """Una longitud enorme no puede hacer que la placa espere indefinidamente."""
    peticion = b'POST /gaveta HTTP/1.1\r\nContent-Length: 999999\r\n\r\n' + b'x' * 512
    assert len(_leer(gavetas, peticion)) == gavetas.MAX_CUERPO


class PlacaFalsa:
    """Lo justo de una Gavetas para ver a donde va cada orden."""
    def __init__(self):
        self.encendidos = []
        self.apagados = 0

    def estado(self):
        return {'objetivo': None}

    def apagar(self):
        self.apagados += 1

    def encender(self, led, terminal='', validas=None):
        self.encendidos.append((led, terminal, validas))
        return True, ''

    def ejecutar_test(self, datos):
        """Delega en el real: estas pruebas mandan ordenes normales, asi que
        tiene que devolver None y dejar pasar al manejo de 'led'."""
        import gavetas as modulo
        return modulo.Gavetas.ejecutar_test(self, datos)


def test_el_cuerpo_leido_acaba_encendiendo_la_gaveta(gavetas):
    """De los bytes del socket a la orden, que es el camino que se rompio."""
    placa = PlacaFalsa()
    cuerpo = gavetas.Gavetas._leer_cuerpo(placa, SocketFalso(_peticion(b'{"led": 7}')))
    respuesta = gavetas.Gavetas._responder(placa, cuerpo)
    assert placa.encendidos == [(7, '', None)]
    assert respuesta['ok'] is True


def test_el_terminal_llega_a_la_placa_para_el_display(gavetas):
    """Sin el, la pantalla solo puede decir un numero de cajon sin contexto."""
    placa = PlacaFalsa()
    respuesta = gavetas.Gavetas._responder(placa, b'{"led": 7, "terminal": "640204"}')
    assert placa.encendidos == [(7, '640204', None)]
    assert respuesta['ok'] is True


def test_la_lista_de_validas_llega_a_la_placa(gavetas):
    """Sin ella, un canal sin microinterruptor cableado se confunde con un robo."""
    placa = PlacaFalsa()
    respuesta = gavetas.Gavetas._responder(
        placa, b'{"led": 7, "terminal": "640204", "validas": [1, 7, 8]}')
    assert placa.encendidos == [(7, '640204', [1, 7, 8])]
    assert respuesta['ok'] is True


def test_apagar_no_enciende_nada(gavetas):
    placa = PlacaFalsa()
    cuerpo = gavetas.Gavetas._leer_cuerpo(placa, SocketFalso(_peticion(b'{"apagar": true}')))
    gavetas.Gavetas._responder(placa, cuerpo)
    assert (placa.apagados, placa.encendidos) == (1, [])


def test_un_led_que_no_es_numero_se_rechaza_con_motivo(gavetas):
    placa = PlacaFalsa()
    respuesta = gavetas.Gavetas._responder(placa, b'{"led": "tres"}')
    assert respuesta['ok'] is False
    assert respuesta['error']
    assert placa.encendidos == []


# ── Tests del modo prueba de cableado ────────────────────────────────────────

class TiraFalsa:
    """Simula un objeto NeoPixel: lista indexable + write()."""
    def __init__(self, n):
        self._pixeles = [(0, 0, 0)] * n
        self.escrituras = 0

    def __setitem__(self, i, color):
        self._pixeles[i] = color

    def __getitem__(self, i):
        return self._pixeles[i]

    def write(self):
        self.escrituras += 1

    def __len__(self):
        return len(self._pixeles)


class PlacaConTira:
    """Placa con tira y expansores simulados para los tests de modo prueba."""

    def __init__(self, n_gavetas=8):
        import types

        class ExpFalso:
            def __init__(self, bits=0):
                self._bits = bits
                self.direccion = 0x20

            def leer(self):
                return self._bits

        mcp_mod = types.ModuleType('mcp23017')
        mcp_mod.CANALES = 16
        mcp_mod.MCP23017 = ExpFalso

        n_exp = (n_gavetas + 15) // 16
        expansores = [ExpFalso(bits=0) for _ in range(n_exp)]
        tira = TiraFalsa(n_gavetas)
        buzzer = type('Buz', (), {'on': lambda s: None, 'off': lambda s: None})()

        import sys
        previo_mcp = sys.modules.get('mcp23017')
        sys.modules['mcp23017'] = mcp_mod
        try:
            import gavetas as gmod
        finally:
            if previo_mcp is None:
                sys.modules.pop('mcp23017', None)
            else:
                sys.modules['mcp23017'] = previo_mcp

        # Construir la instancia a mano sin pasar por crear()
        obj = object.__new__(gmod.Gavetas)
        obj.expansores = expansores
        obj.tira = tira
        obj.buzzer = buzzer
        obj.device_id = 'test'
        obj.n_gavetas = n_gavetas
        obj.objetivo = None
        obj.terminal = ''
        obj.recogida = False
        obj.equivocadas = set()
        obj.esperando_devolucion = False
        obj.parpadeo = False
        obj.herr = None
        obj.herr_modo = None
        obj.herr_devuelta = False
        obj.herramientas = set()
        obj._aviso_hasta_ms = 0
        obj._extra_valida = None
        obj.validas = None
        # Los mismos valores por defecto que pone __init__: esta instancia se
        # monta a mano, asi que cada atributo nuevo del firmware hay que
        # repetirlo aqui o el banco de pruebas deja de parecerse a la placa.
        obj.invertir = False
        obj.ignorar = set()
        obj.invertidos = set()
        obj.bloques = None
        obj._mapa = None
        obj.fuera = set()
        obj._ultima_lectura_ms = 0
        obj._cambio_pendiente = {}
        obj._zumbido_hasta_ms = 0
        obj._zumbido_encendido = False
        obj._beep_hasta_ms = 0
        obj._parpadeo_hasta_ms = 0
        obj._parpadeo_encendido = True
        obj._en_prueba = False
        obj._servidor = None
        obj.leds_por_gaveta = 1
        obj._led_pin = None
        obj.brillo = dict(gmod.BRILLO_DEFECTO)
        self.obj = obj
        self.tira = tira
        self.expansores = expansores

    def responder(self, cuerpo):
        import gavetas as gmod
        return gmod.Gavetas._responder(self.obj, cuerpo)

    def aplicar_cambio(self, gaveta, ahora_fuera):
        import gavetas as gmod
        return gmod.Gavetas._aplicar_cambio(self.obj, gaveta, ahora_fuera)


@pytest.fixture
def placa_con_tira(gavetas):
    """Placa con 8 gavetas y tira simulada, importando el modulo ya cargado."""
    import types

    mcp_mod = types.ModuleType('mcp23017')
    mcp_mod.CANALES = 16

    class ExpFalso:
        def __init__(self):
            self._bits = 0
            self.direccion = 0x20

        def leer(self):
            return self._bits

    n = 8
    expansores = [ExpFalso()]
    tira = TiraFalsa(n)
    buzzer = type('Buz', (), {'on': lambda s: None, 'off': lambda s: None})()

    obj = object.__new__(gavetas.Gavetas)
    obj.expansores = expansores
    obj.tira = tira
    obj.buzzer = buzzer
    obj.device_id = 'test'
    obj.n_gavetas = n
    obj.objetivo = None
    obj.terminal = ''
    obj.recogida = False
    obj.equivocadas = set()
    obj.esperando_devolucion = False
    obj.parpadeo = False
    obj.herr = None
    obj.herr_modo = None
    obj.herr_devuelta = False
    obj.herramientas = set()
    obj._aviso_hasta_ms = 0
    obj._extra_valida = None
    obj.validas = None
    obj.canales_error = set()
    # Igual que en el otro banco de arriba: los defectos de __init__ para la
    # lectura de micros (normalmente cerrado y ningun canal ignorado).
    obj.invertir = False
    obj.ignorar = set()
    obj.invertidos = set()
    obj.bloques = None
    obj._mapa = None
    obj.fuera = set()
    obj._ultima_lectura_ms = 0
    obj._cambio_pendiente = {}
    obj._zumbido_hasta_ms = 0
    obj._zumbido_encendido = False
    obj._beep_hasta_ms = 0
    obj._parpadeo_hasta_ms = 0
    obj._parpadeo_encendido = True
    obj._en_prueba = False
    obj._prueba_desde_ms = 0
    obj._servidor = None
    obj.leds_por_gaveta = 1
    obj._led_pin = None
    obj.brillo = dict(gavetas.BRILLO_DEFECTO)

    return obj, tira, expansores


def test_arranque_lee_micros_sin_estado_previo(gavetas, placa_con_tira, monkeypatch):
    _, _, expansores = placa_con_tira
    expansores[0]._bits = 1 << 2
    monkeypatch.setattr(gavetas.Gavetas, '_abrir_servidor', lambda self: None)
    monkeypatch.setattr(gavetas.Gavetas, '_avisar', lambda *args: None)
    obj = gavetas.Gavetas(expansores, TiraFalsa(16), None, 'test')
    assert obj.fuera == {3}
    assert obj.canales_error == set()


@pytest.mark.parametrize('devolucion', [False, True])
def test_fallo_i2c_no_inventa_devolucion_de_gaveta_en_uso(
        gavetas, placa_con_tira, monkeypatch, devolucion):
    obj, tira, expansores = placa_con_tira
    avisos = []
    obj._avisar = lambda *args: avisos.append(args)
    expansores[0]._bits = 1 << 2
    obj.encender(3, '640204', [3])
    obj.marcar_espera_devolucion(devolucion)
    assert obj.recogida

    def sin_respuesta():
        raise OSError('I2C sin respuesta')

    monkeypatch.setattr(expansores[0], 'leer', sin_respuesta)
    obj._atender_micros(100)
    obj._atender_micros(200)

    assert obj.canales_error == set(range(1, 17))
    assert obj.fuera == {3}
    assert obj.recogida
    assert not obj.equivocadas
    assert tira[2] == gavetas.COLOR_EN_USO
    assert avisos == []

    monkeypatch.setattr(expansores[0], 'leer', lambda: 1 << 2)
    obj._atender_micros(300)
    assert obj.canales_error == set()
    assert obj.recogida and obj.fuera == {3}
    assert not obj.equivocadas and avisos == []


def test_fallo_i2c_no_impide_leer_otro_expansor(gavetas, placa_con_tira, monkeypatch):
    obj, _, expansores = placa_con_tira
    sano = type(expansores[0])()
    sano.direccion = 0x21
    sano._bits = 1
    expansores.append(sano)
    obj.fuera = {3}

    def sin_respuesta():
        raise OSError('I2C sin respuesta')

    monkeypatch.setattr(expansores[0], 'leer', sin_respuesta)
    assert obj._leer_micros() == {3, 17}
    assert obj.canales_error == set(range(1, 17))


def test_error_i2c_reinicia_antirrebote_sin_ocultar_devolucion_real(
        gavetas, placa_con_tira, monkeypatch):
    obj, _, expansores = placa_con_tira
    avisos = []
    obj._avisar = lambda *args: avisos.append(args)
    expansores[0]._bits = 1 << 2
    obj.encender(3, '640204', [3])
    expansores[0]._bits = 0
    obj._atender_micros(100)
    assert obj._cambio_pendiente == {3: 100}
    leer = expansores[0].leer

    def sin_respuesta():
        raise OSError('I2C sin respuesta')

    monkeypatch.setattr(expansores[0], 'leer', sin_respuesta)
    obj._atender_micros(200)
    assert obj._cambio_pendiente == {}
    monkeypatch.setattr(expansores[0], 'leer', leer)
    obj._atender_micros(300)
    assert obj.recogida
    obj._atender_micros(400)
    assert not obj.recogida
    assert obj.equivocadas == {3}
    assert avisos == [(3, False, 'devuelta_temprana')]
    assert obj.canales_error == set()


def test_test_led_enciende_solo_ese_pixel(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    resp = gavetas.Gavetas._responder(obj, b'{"test_led": 3, "color": [100, 0, 0]}')
    assert resp['ok'] is True
    assert resp['test_led'] == 3
    assert tira[2] == (100, 0, 0)       # pixel 3 encendido (0-based)
    assert tira[0] == (0, 0, 0)         # resto apagados
    assert tira[7] == (0, 0, 0)
    assert tira.escrituras >= 1


def test_test_led_apaga_el_resto(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    # Encendemos el 5 primero
    gavetas.Gavetas._responder(obj, b'{"test_led": 5, "color": [0, 100, 0]}')
    # Luego el 2: el 5 debe apagarse
    gavetas.Gavetas._responder(obj, b'{"test_led": 2, "color": [0, 100, 0]}')
    assert tira[1] == (0, 100, 0)
    assert tira[4] == (0, 0, 0)


def test_test_led_fuera_de_rango_devuelve_error(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    resp = gavetas.Gavetas._responder(obj, b'{"test_led": 99}')
    assert resp['ok'] is False
    assert 'rango' in resp['error']


def test_test_led_activa_modo_prueba(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    obj.objetivo = 3   # habia un objetivo activo
    gavetas.Gavetas._responder(obj, b'{"test_led": 1}')
    assert obj._en_prueba is True
    assert obj.objetivo is None   # lo limpia al entrar en prueba


def test_test_todos_enciende_n_gavetas(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    resp = gavetas.Gavetas._responder(obj, b'{"test_todos": true, "color": [60, 60, 60]}')
    assert resp['ok'] is True
    assert resp['gavetas'] == 8
    for i in range(8):
        assert tira[i] == (60, 60, 60)


def test_test_micros_devuelve_fuera_y_puestas(gavetas, placa_con_tira):
    obj, _, expansores = placa_con_tira
    # Simulamos gaveta 1 y 3 fuera (bits 0 y 2 a 1)
    expansores[0]._bits = 0b00000101
    obj.fuera = set()
    resp = gavetas.Gavetas._responder(obj, b'{"test_micros": true}')
    assert resp['ok'] is True
    assert 1 in resp['fuera']
    assert 3 in resp['fuera']
    assert 2 not in resp['fuera']
    assert resp['total'] == 8


def test_test_micros_informa_los_canales_con_error(gavetas, placa_con_tira):
    """Un expansor que no responde no es "todo puesto": Admin necesita verlo
    distinto de una gaveta cerrada de verdad para no confiarse."""
    obj, _, expansores = placa_con_tira
    expansores[0].leer = lambda: (_ for _ in ()).throw(OSError('bus I2C caido'))

    resp = gavetas.Gavetas._responder(obj, b'{"test_micros": true}')

    assert resp['ok'] is True
    assert resp['fuera'] == []
    assert resp['puestas'] == []          # ni fuera ni puesta: no se sabe, es un fallo de lectura
    assert resp['canales_error'] == list(range(1, 17))   # los 16 canales del expansor caido


def test_test_fin_sale_del_modo_prueba_y_apaga(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    # Entrar en prueba
    gavetas.Gavetas._responder(obj, b'{"test_led": 4, "color": [0, 0, 100]}')
    assert obj._en_prueba is True
    # Salir
    resp = gavetas.Gavetas._responder(obj, b'{"test_fin": true}')
    assert resp['ok'] is True
    assert obj._en_prueba is False
    assert all(tira[i] == (0, 0, 0) for i in range(8))


def test_el_modo_prueba_caduca_solo_sin_actividad(gavetas, placa_con_tira, monkeypatch):
    """Sin esta red de seguridad, cerrar el navegador a medio probar el
    cableado dejaria un LED encendido para siempre: nadie manda mas comandos."""
    obj, tira, _ = placa_con_tira
    reloj = types.ModuleType('time')
    reloj.ticks_diff = lambda a, b: a - b
    reloj.ticks_add = lambda a, b: a + b
    reloj.ticks_ms = lambda: 0
    monkeypatch.setattr(gavetas, 'time', reloj)

    gavetas.Gavetas._responder(obj, b'{"test_led": 3, "color": [100, 0, 0]}')
    assert obj._en_prueba is True
    assert tira[2] == (100, 0, 0)

    gavetas.Gavetas._atender_timeout_prueba(obj, gavetas.TEST_TIMEOUT_MS - 1000)
    assert obj._en_prueba is True   # todavia no ha pasado el timeout

    gavetas.Gavetas._atender_timeout_prueba(obj, gavetas.TEST_TIMEOUT_MS + 1000)
    assert obj._en_prueba is False
    assert obj.objetivo is None
    assert all(tira[i] == (0, 0, 0) for i in range(8))


def test_seguir_pidiendo_micros_durante_la_prueba_no_deja_caducar(gavetas, placa_con_tira, monkeypatch):
    """Mientras Admin sigue sondeando test_micros (la prueba guiada lo hace
    sin parar), el timeout no puede saltar aunque haya pasado mucho rato."""
    obj, _, _ = placa_con_tira
    reloj = types.ModuleType('time')
    reloj.ticks_diff = lambda a, b: a - b
    reloj.ticks_add = lambda a, b: a + b
    ahora = [0]
    reloj.ticks_ms = lambda: ahora[0]
    monkeypatch.setattr(gavetas, 'time', reloj)

    gavetas.Gavetas._responder(obj, b'{"test_led": 3}')
    assert obj._en_prueba is True

    ahora[0] = gavetas.TEST_TIMEOUT_MS - 1000
    gavetas.Gavetas._responder(obj, b'{"test_micros": true}')   # late "sigo aqui"

    # Sin el refresco de arriba, este instante ya habria caducado (arranco en 0).
    gavetas.Gavetas._atender_timeout_prueba(obj, ahora[0] + 1000)
    assert obj._en_prueba is True


def test_una_gaveta_ya_fuera_al_empezar_cuenta_como_robada(gavetas, placa_con_tira):
    """Al empezar un terminal, TODAS las demas tienen que estar en su sitio.

    Antes se tomaba una foto y lo que ya estaba fuera se daba por bueno: si
    alguien se habia llevado un cajon a otro puesto, nadie se enteraba hasta
    que el operario iba a por el a mitad del engaste.
    """
    obj, tira, expansores = placa_con_tira
    obj._avisar = lambda *a: None
    expansores[0]._bits = 0b00000100      # gaveta 3 fuera antes de empezar

    ok, _ = gavetas.Gavetas.encender(obj, 5, '640204')

    assert ok is True
    assert obj.equivocadas == {3}
    assert obj.terminal == '640204'
    assert tira[4] == gavetas.COLOR_OBJETIVO   # la 5 sigue pidiendose en verde


def test_un_canal_sin_gaveta_configurada_no_cuenta_como_robada(gavetas, placa_con_tira):
    """Un expansor de 16 canales con un solo microinterruptor cableado deja
    el resto flotando con el pull-up interno: siempre leen 'fuera'. Sin la
    lista de validas eso se confundiria con una gaveta robada para siempre.
    """
    obj, tira, expansores = placa_con_tira
    obj._avisar = lambda *a: None
    expansores[0]._bits = 0b00000100      # gaveta 3 "fuera" (sin cablear)

    ok, _ = gavetas.Gavetas.encender(obj, 5, '640204', validas=[5])

    assert ok is True
    assert obj.equivocadas == set()
    assert tira[2] == gavetas.COLOR_APAGADO    # la 3 no se pinta de rojo


def test_un_cambio_en_canal_no_configurado_no_avisa_ni_alarma(gavetas, placa_con_tira):
    """Igual que arriba pero durante el trabajo, no solo al empezar."""
    obj, _, _ = placa_con_tira
    avisos = []
    obj._avisar = lambda *a: avisos.append(a)
    obj.objetivo = 5
    obj.validas = {5}

    gavetas.Gavetas._aplicar_cambio(obj, 9, True)

    assert obj.equivocadas == set()
    assert avisos == []
    assert 9 in obj.fuera   # se sigue registrando en crudo, para diagnostico


def test_la_gaveta_objetivo_manda_aunque_no_este_en_validas(gavetas, placa_con_tira, monkeypatch):
    """Un desajuste entre lo que manda el servidor y su propia lista de
    validas no puede romper el camino principal: el objetivo siempre cuenta."""
    obj, _, _ = placa_con_tira
    reloj = types.ModuleType('time')
    reloj.ticks_diff = lambda a, b: a - b
    reloj.ticks_add = lambda a, b: a + b
    reloj.ticks_ms = lambda: 0
    monkeypatch.setattr(gavetas, 'time', reloj)
    obj._avisar = lambda *a: None
    obj.objetivo = 5
    obj.validas = {1, 2}   # el propio 5 no esta, por lo que sea

    gavetas.Gavetas._aplicar_cambio(obj, 5, True)

    assert obj.recogida is True


def test_el_rojo_de_la_gaveta_robada_parpadea(gavetas, placa_con_tira, monkeypatch):
    """Un rojo fijo se deja de mirar; el que parpadea, no."""
    obj, tira, _ = placa_con_tira
    # CPython no trae los ticks_* de MicroPython; en un contador que no
    # desborda son una resta y una suma normales.
    reloj = types.ModuleType('time')
    reloj.ticks_diff = lambda a, b: a - b
    reloj.ticks_add = lambda a, b: a + b
    monkeypatch.setattr(gavetas, 'time', reloj)

    obj.equivocadas = {3}
    obj._parpadeo_hasta_ms = 0
    obj._parpadeo_encendido = True

    gavetas.Gavetas._atender_parpadeo(obj, 10_000)
    assert tira[2] == gavetas.COLOR_APAGADO

    obj._parpadeo_hasta_ms = 0
    gavetas.Gavetas._atender_parpadeo(obj, 20_000)
    assert tira[2] == gavetas.COLOR_ERROR


def test_en_modo_prueba_cambio_micro_no_toca_los_leds(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    # Encender LED 5 en modo prueba
    gavetas.Gavetas._responder(obj, b'{"test_led": 5, "color": [0, 0, 100]}')
    color_antes = tira[4]
    assert color_antes == (0, 0, 100)
    # Simular que se abre el micro de la gaveta 2
    gavetas.Gavetas._aplicar_cambio(obj, 2, True)
    # El LED 5 no debe haberse tocado
    assert tira[4] == (0, 0, 100)
    # Y el buzzer tampoco debe haber sonado (obj.equivocadas vacio porque _iniciar_prueba lo limpia)
    assert not obj.equivocadas


# ── Brillo por color ─────────────────────────────────────────────────────

def test_brillo_por_defecto_coincide_con_los_colores_de_siempre(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    assert obj.brillo == {'objetivo': 70, 'en_uso': 90, 'error': 110}
    assert obj.brillo == gavetas.BRILLO_DEFECTO


def test_configurar_brillo_cambia_solo_lo_que_llega(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    cambio = gavetas.Gavetas.configurar_brillo(obj, {'objetivo': 20})
    assert cambio is True
    assert obj.brillo == {'objetivo': 20, 'en_uso': 90, 'error': 110}


def test_configurar_brillo_fuera_de_rango_se_ignora(gavetas, placa_con_tira):
    """No hay forma de subir a 255: BRILLO_MAX es el tope de seguridad."""
    obj, _, _ = placa_con_tira
    cambio = gavetas.Gavetas.configurar_brillo(
        obj, {'objetivo': 255, 'en_uso': -1, 'error': 'no numero'})
    assert cambio is False
    assert obj.brillo == gavetas.BRILLO_DEFECTO


def test_configurar_brillo_sin_cambios_devuelve_false(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    assert gavetas.Gavetas.configurar_brillo(obj, dict(gavetas.BRILLO_DEFECTO)) is False


def test_configurar_brillo_repinta_el_objetivo_en_curso(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    obj.objetivo = 3
    obj.fuera = set()
    tira[2] = (0, 70, 0)   # como lo dejaria encender() con el brillo por defecto

    gavetas.Gavetas.configurar_brillo(obj, {'objetivo': 25})

    assert tira[2] == (0, 25, 0)


# ── Apertura del puerto 80 ────────────────────────────────────────────────
#
# Una placa puede detectar sus expansores, encender gavetas y mandar latidos
# con el puerto 80 cerrado: desde Admin se ve sana y el unico sintoma es un
# ConnectionRefusedError al empujarle una orden. Estos dos tests fijan lo que
# costo encontrar ese fallo.

class _SocketEspia:
    """Socket de mentira que apunta como lo han llamado."""

    def __init__(self, registro, fallar_en=None):
        self._registro = registro
        self._fallar_en = fallar_en
        self.cerrado = False

    def _paso(self, nombre, *args):
        self._registro.append((nombre, args))
        if self._fallar_en == nombre:
            raise OSError(112, 'EADDRINUSE')

    def setsockopt(self, *a):
        self._paso('setsockopt')

    def bind(self, direccion):
        self._paso('bind', direccion)

    def listen(self, n):
        self._paso('listen')

    def settimeout(self, t):
        self._paso('settimeout')

    def close(self):
        self.cerrado = True


def _con_socket_falso(gavetas, monkeypatch, fallar_en=None):
    """Sustituye el modulo socket de gavetas.py y devuelve (registro, sockets)."""
    registro = []
    creados = []

    def socket_falso():
        s = _SocketEspia(registro, fallar_en)
        creados.append(s)
        return s

    def getaddrinfo(host, port, *a):
        registro.append(('getaddrinfo', (host, port)))
        # Se devuelve un valor DISTINTO de la tupla cruda a proposito: asi el
        # test puede distinguir un bind(getaddrinfo(...)) de un bind(("0.0.0.0",
        # 80)), que es justo el fallo que se esta fijando.
        return [(2, 1, 0, '', RESUELTA)]

    falso = types.SimpleNamespace(
        socket=socket_falso,
        SOCK_STREAM=1,
        SOL_SOCKET=1,
        SO_REUSEADDR=2,
        getaddrinfo=getaddrinfo,
    )
    monkeypatch.setattr(gavetas, 'socket', falso)
    return registro, creados


# Lo que "resuelve" el getaddrinfo de mentira: no se parece a la tupla cruda.
RESUELTA = ('0.0.0.0-resuelta', 80)


def test_el_puerto_80_se_abre_con_la_direccion_de_getaddrinfo(gavetas, monkeypatch):
    """bind() tiene que recibir lo que devuelve getaddrinfo, no una tupla cruda.

    En MicroPython no son equivalentes: con la tupla cruda el bind puede
    fallar en silencio y dejar la placa sin escuchar a nadie.
    """
    registro, _ = _con_socket_falso(gavetas, monkeypatch)
    placa = types.SimpleNamespace()

    servidor = gavetas.Gavetas._abrir_servidor(placa)

    assert servidor is not None
    pasos = dict(registro)
    assert pasos.get('getaddrinfo') == ('0.0.0.0', gavetas.PUERTO_HTTP)
    assert pasos.get('bind') == (RESUELTA,), 'bind no uso la direccion resuelta'
    nombres = [n for n, _ in registro]
    assert nombres.index('listen') < nombres.index('settimeout')


def test_si_el_bind_falla_el_socket_se_cierra(gavetas, monkeypatch):
    """Sin cerrarlo, cada reintento dejaria un descriptor colgado."""
    _, creados = _con_socket_falso(gavetas, monkeypatch, fallar_en='bind')
    placa = types.SimpleNamespace()

    assert gavetas.Gavetas._abrir_servidor(placa) is None
    assert creados and creados[0].cerrado, 'el socket fallido quedo sin cerrar'


# ── Fase de "esperando devolucion" (parpadeo azul -> confirmacion verde) ────

def _reloj_falso(monkeypatch, modulo):
    reloj = types.ModuleType('time')
    reloj.ticks_diff = lambda a, b: a - b
    reloj.ticks_add = lambda a, b: a + b
    monkeypatch.setattr(modulo, 'time', reloj)


def test_marcar_espera_devolucion_cambia_solo_si_es_distinto(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    assert gavetas.Gavetas.marcar_espera_devolucion(obj, True) is True
    assert obj.esperando_devolucion is True
    assert gavetas.Gavetas.marcar_espera_devolucion(obj, True) is False
    assert gavetas.Gavetas.marcar_espera_devolucion(obj, False) is True
    assert obj.esperando_devolucion is False


def test_el_azul_del_objetivo_parpadea_mientras_espera_devolucion(gavetas, placa_con_tira, monkeypatch):
    """Sin esto el LED se queda azul fijo todo el rato que dura el engaste,
    sin ningun aviso de 'toca devolver esto ya'."""
    _reloj_falso(monkeypatch, gavetas)
    obj, tira, _ = placa_con_tira
    obj.objetivo = 3
    obj.fuera = {3}   # sacada, en uso
    obj.esperando_devolucion = True
    obj._parpadeo_hasta_ms = 0
    obj._parpadeo_encendido = True

    gavetas.Gavetas._atender_parpadeo(obj, 10_000)
    assert tira[2] == gavetas.COLOR_APAGADO

    obj._parpadeo_hasta_ms = 0
    gavetas.Gavetas._atender_parpadeo(obj, 20_000)
    assert tira[2] == gavetas.COLOR_EN_USO


def test_sin_esperar_devolucion_el_objetivo_no_parpadea(gavetas, placa_con_tira, monkeypatch):
    _reloj_falso(monkeypatch, gavetas)
    obj, tira, _ = placa_con_tira
    obj.objetivo = 3
    obj.fuera = {3}
    obj.esperando_devolucion = False
    tira[2] = gavetas.COLOR_EN_USO

    gavetas.Gavetas._atender_parpadeo(obj, 10_000)

    assert tira[2] == gavetas.COLOR_EN_USO   # nadie lo toca: sigue fijo


def test_los_dos_parpadeos_conviven_con_una_sola_escritura(gavetas, placa_con_tira, monkeypatch):
    """Rojo de una equivocada + azul del objetivo esperando devolucion, a la
    vez, con una unica llamada a tira.write() por vuelta."""
    _reloj_falso(monkeypatch, gavetas)
    obj, tira, _ = placa_con_tira
    obj.objetivo = 3
    obj.fuera = {3, 5}
    obj.equivocadas = {5}
    obj.esperando_devolucion = True
    obj._parpadeo_hasta_ms = 0
    obj._parpadeo_encendido = True

    escrituras_antes = tira.escrituras
    gavetas.Gavetas._atender_parpadeo(obj, 10_000)

    assert tira.escrituras == escrituras_antes + 1
    assert tira[2] == gavetas.COLOR_APAGADO   # objetivo, apagado en este ciclo
    assert tira[4] == gavetas.COLOR_APAGADO   # equivocada, apagado en este ciclo


def test_devolver_la_gaveta_esperada_confirma_en_verde(gavetas, placa_con_tira):
    """Cuando la pantalla ya habia pedido la devolucion, el verde fijo es la
    confirmacion: la pantalla apagara casi al instante despues."""
    obj, tira, _ = placa_con_tira
    obj._avisar = lambda *a: None
    obj.objetivo = 3
    obj.fuera = {3}
    obj.recogida = True
    obj.esperando_devolucion = True

    gavetas.Gavetas._aplicar_cambio(obj, 3, False)

    assert obj.esperando_devolucion is False
    assert tira[2] == gavetas.COLOR_OBJETIVO
    assert obj.recogida is True   # no se toca: la pantalla ya sabe que se recogio


def test_devolver_antes_de_que_lo_pidan_es_error_rojo_y_zumbido(gavetas, placa_con_tira):
    """Devolverla a media faena, sin que nadie lo haya pedido, es un error
    como cualquier gaveta equivocada: rojo parpadeando y zumbador, no una
    vuelta silenciosa a verde."""
    obj, tira, _ = placa_con_tira
    obj._avisar = lambda *a: None
    obj.objetivo = 3
    obj.fuera = {3}
    obj.recogida = True
    obj.esperando_devolucion = False

    gavetas.Gavetas._aplicar_cambio(obj, 3, False)

    assert tira[2] == gavetas.COLOR_ERROR
    assert obj.equivocadas == {3}
    # Se resetea para que si la vuelven a sacar cuente como una recogida real.
    assert obj.recogida is False


def test_sacarla_de_nuevo_corrige_el_error_de_devolucion_temprana(gavetas, placa_con_tira):
    """Si la habian devuelto antes de tiempo (rojo + zumbador) y el operario
    la saca de nuevo, el error se corrige: deja de estar en equivocadas y,
    si no queda ninguna otra, el zumbador se calla."""
    obj, tira, _ = placa_con_tira
    obj._avisar = lambda *a: None
    obj.objetivo = 3
    obj.fuera = set()
    obj.equivocadas = {3}
    obj.recogida = False

    gavetas.Gavetas._aplicar_cambio(obj, 3, True)

    assert obj.recogida is True
    assert obj.equivocadas == set()
    assert tira[2] == gavetas.COLOR_EN_USO


def test_estado_incluye_esperando_devolucion(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    obj.esperando_devolucion = True
    assert gavetas.Gavetas.estado(obj)['esperando_devolucion'] is True


# ── Vigilancia constante de gavetas ajenas (rojo siempre, pitido solo en engaste) ──

def test_una_gaveta_ajena_parpadea_en_rojo_incluso_en_reposo(gavetas, placa_con_tira):
    """Antes, sin objetivo (nadie haciendo un engaste), una gaveta que no
    tocaba no se encendia ni parpadeaba: quedaba sin vigilar."""
    obj, _, _ = placa_con_tira
    avisos = []
    obj._avisar = lambda *a: avisos.append(a)
    obj.objetivo = None

    gavetas.Gavetas._aplicar_cambio(obj, 5, True)

    assert obj.equivocadas == {5}
    assert avisos == [(5, True, 'sin_objetivo')]


def test_zumbador_callado_en_reposo_aunque_haya_equivocadas(gavetas, placa_con_tira, monkeypatch):
    _reloj_falso(monkeypatch, gavetas)
    obj, _, _ = placa_con_tira
    sonados = []
    obj._sonar = lambda nota: sonados.append(nota)
    obj._patron = None
    obj._patron_paso = 0
    obj._patron_hasta_ms = 0
    obj.objetivo = None
    obj.equivocadas = {5}
    obj._zumbido_hasta_ms = 0
    obj._zumbido_encendido = False

    gavetas.Gavetas._atender_zumbador(obj, 10_000)

    assert sonados == []


def test_zumbador_suena_si_hay_engaste_activo(gavetas, placa_con_tira, monkeypatch):
    _reloj_falso(monkeypatch, gavetas)
    obj, _, _ = placa_con_tira
    sonados = []
    obj._sonar = lambda nota: sonados.append(nota)
    obj._patron = None
    obj._patron_paso = 0
    obj._patron_hasta_ms = 0
    obj.objetivo = 3
    obj.equivocadas = {5}
    obj._zumbido_hasta_ms = 0
    obj._zumbido_encendido = False

    gavetas.Gavetas._atender_zumbador(obj, 10_000)

    assert sonados == [gavetas.NOTA_ALARMA]


def test_corregir_una_gaveta_ajena_en_reposo_avisa_sin_objetivo(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    avisos = []
    obj._avisar = lambda *a: avisos.append(a)
    obj.objetivo = None
    obj.equivocadas = {5}

    gavetas.Gavetas._aplicar_cambio(obj, 5, False)

    assert obj.equivocadas == set()
    assert avisos == [(5, False, 'sin_objetivo')]


def test_una_gaveta_ajena_durante_engaste_sigue_avisando_equivocada(gavetas, placa_con_tira):
    """No se rompe el camino de siempre: con un engaste activo el resultado
    sigue siendo 'equivocada'/'corregida', no 'sin_objetivo'."""
    obj, _, _ = placa_con_tira
    avisos = []
    obj._avisar = lambda *a: avisos.append(a)
    obj.objetivo = 3

    gavetas.Gavetas._aplicar_cambio(obj, 5, True)
    assert avisos[-1] == (5, True, 'equivocada')

    gavetas.Gavetas._aplicar_cambio(obj, 5, False)
    assert avisos[-1] == (5, False, 'corregida')


# ── Verde fijo / verde parpadeando ("cogela ya") ─────────────────────────────

def test_marcar_parpadeo_cambia_solo_si_es_distinto(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    assert gavetas.Gavetas.marcar_parpadeo(obj, True) is True
    assert obj.parpadeo is True
    assert gavetas.Gavetas.marcar_parpadeo(obj, True) is False
    assert gavetas.Gavetas.marcar_parpadeo(obj, False) is True


def test_el_verde_del_objetivo_parpadea_si_se_pide_y_sigue_dentro(gavetas, placa_con_tira, monkeypatch):
    _reloj_falso(monkeypatch, gavetas)
    obj, tira, _ = placa_con_tira
    obj.objetivo = 3
    obj.fuera = set()
    obj.parpadeo = True
    obj._parpadeo_hasta_ms = 0
    obj._parpadeo_encendido = True

    gavetas.Gavetas._atender_parpadeo(obj, 10_000)
    assert tira[2] == gavetas.COLOR_APAGADO

    obj._parpadeo_hasta_ms = 0
    gavetas.Gavetas._atender_parpadeo(obj, 20_000)
    assert tira[2] == gavetas.COLOR_OBJETIVO


def test_en_verde_fijo_el_objetivo_no_parpadea(gavetas, placa_con_tira, monkeypatch):
    _reloj_falso(monkeypatch, gavetas)
    obj, tira, _ = placa_con_tira
    obj.objetivo = 3
    obj.fuera = set()
    obj.parpadeo = False
    tira[2] = gavetas.COLOR_OBJETIVO

    gavetas.Gavetas._atender_parpadeo(obj, 10_000)

    assert tira[2] == gavetas.COLOR_OBJETIVO


def test_ya_cogida_deja_de_parpadear(gavetas, placa_con_tira, monkeypatch):
    """Con la gaveta fuera el azul de 'en uso' manda: el verde ya no parpadea."""
    _reloj_falso(monkeypatch, gavetas)
    obj, tira, _ = placa_con_tira
    obj.objetivo = 3
    obj.fuera = {3}
    obj.parpadeo = True
    tira[2] = gavetas.COLOR_EN_USO

    gavetas.Gavetas._atender_parpadeo(obj, 10_000)

    assert tira[2] == gavetas.COLOR_EN_USO


def test_volver_a_fijo_repinta_el_objetivo(gavetas, placa_con_tira):
    """Si se fija justo en la fase oscura del parpadeo, no puede quedarse apagado."""
    obj, tira, _ = placa_con_tira
    obj.objetivo = 3
    obj.fuera = set()
    obj.parpadeo = True
    tira[2] = gavetas.COLOR_APAGADO

    gavetas.Gavetas.marcar_parpadeo(obj, False)

    assert tira[2] == gavetas.COLOR_OBJETIVO


def test_una_herramienta_cogida_no_es_gaveta_robada_tras_apagar(gavetas, placa_con_tira):
    """La maquina que se coge al empezar queda fuera todo el engaste: el servidor
    no la manda en 'validas', y al apagar su orden deja de contar como valida."""
    obj, _, _ = placa_con_tira
    obj._avisar = lambda *a: None
    obj._leer_micros = lambda: set()

    gavetas.Gavetas.encender(obj, 5, 'FRESA', [1, 2, 3])
    assert obj.validas == {1, 2, 3, 5}
    gavetas.Gavetas.apagar(obj)
    assert obj.validas == {1, 2, 3}
    assert not gavetas.Gavetas._es_gaveta_real(obj, 5)


# ── Herramienta de la maquina: azul en uso, rojo parpadeando al devolver ─────

def test_herramienta_en_uso_se_pinta_azul_y_sobrevive_a_apagar(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    obj.fuera = {5}   # la herramienta esta fuera, en uso

    assert gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'en_uso'}) is True
    assert tira[4] == gavetas.COLOR_EN_USO
    # Una orden de terminal que se enciende y se apaga no se la lleva.
    gavetas.Gavetas.apagar(obj)
    assert tira[4] == gavetas.COLOR_EN_USO
    assert gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'en_uso'}) is False


def test_herramienta_a_devolver_parpadea_en_azul(gavetas, placa_con_tira, monkeypatch):
    _reloj_falso(monkeypatch, gavetas)
    obj, tira, _ = placa_con_tira
    obj.fuera = {5}
    gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'en_uso'})
    gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'devolver'})
    assert tira[4] == gavetas.COLOR_EN_USO

    obj._parpadeo_hasta_ms = 0
    obj._parpadeo_encendido = True
    gavetas.Gavetas._atender_parpadeo(obj, 10_000)
    assert tira[4] == gavetas.COLOR_APAGADO
    obj._parpadeo_hasta_ms = 0
    gavetas.Gavetas._atender_parpadeo(obj, 20_000)
    assert tira[4] == gavetas.COLOR_EN_USO


def test_devolver_la_herramienta_la_confirma_y_pone_el_verde_fijo(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    avisos = []
    obj._avisar = lambda *a: avisos.append(a)
    obj._lanzar = lambda *a: None
    obj.fuera = {5}
    gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'devolver'})

    gavetas.Gavetas._aplicar_cambio(obj, 5, False)

    assert obj.herr_devuelta is True
    assert tira[4] == gavetas.COLOR_OBJETIVO
    assert avisos == [(5, False, 'herramienta_devuelta')]
    assert obj.equivocadas == set()


def test_sacar_la_herramienta_en_uso_no_es_gaveta_robada(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    avisos = []
    obj._avisar = lambda *a: avisos.append(a)
    gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'en_uso'})

    gavetas.Gavetas._aplicar_cambio(obj, 5, True)
    gavetas.Gavetas._aplicar_cambio(obj, 5, False)

    assert avisos == [] and obj.equivocadas == set() and obj.herr_devuelta is False


def test_herramienta_no_seleccionada_parpadea_rojo_en_reposo(
        gavetas, placa_con_tira, monkeypatch):
    _reloj_falso(monkeypatch, gavetas)
    obj, tira, _ = placa_con_tira
    obj._avisar = lambda *a: None
    obj.fuera = set()
    gavetas.Gavetas.configurar_herramientas(obj, [5, 6])

    gavetas.Gavetas._aplicar_cambio(obj, 5, True)
    obj._parpadeo_hasta_ms = 0
    obj._parpadeo_encendido = True
    gavetas.Gavetas._atender_parpadeo(obj, 10_000)
    assert tira[4] == gavetas.COLOR_APAGADO
    gavetas.Gavetas.configurar_herramientas(obj, [5, 6])
    assert tira[4] == gavetas.COLOR_APAGADO
    obj._parpadeo_hasta_ms = 0
    gavetas.Gavetas._atender_parpadeo(obj, 20_000)

    assert obj.equivocadas == {5}
    assert tira[4] == gavetas.COLOR_ERROR


def test_durante_engaste_alarma_herramienta_distinta_a_la_en_uso(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    obj._avisar = lambda *a: None
    obj._leer_micros = lambda: set()
    gavetas.Gavetas.configurar_herramientas(obj, [5, 6])
    gavetas.Gavetas.encender(obj, 1, '640204', validas=[1, 2])
    gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'en_uso'})

    gavetas.Gavetas._aplicar_cambio(obj, 5, True)
    gavetas.Gavetas._aplicar_cambio(obj, 6, True)

    assert obj.equivocadas == {6}
    assert tira[5] == gavetas.COLOR_ERROR


def test_desasignar_herramienta_limpia_su_alerta(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    obj._avisar = lambda *a: None
    gavetas.Gavetas.configurar_herramientas(obj, [5])
    gavetas.Gavetas._aplicar_cambio(obj, 5, True)

    gavetas.Gavetas.configurar_herramientas(obj, [])

    assert obj.equivocadas == set()
    assert tira[4] == gavetas.COLOR_APAGADO


def test_pedir_devolver_con_la_herramienta_ya_dentro_confirma_al_momento(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    obj._avisar = lambda *a: None
    obj._lanzar = lambda *a: None
    obj.fuera = set()

    gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'devolver'})

    assert obj.herr_devuelta is True


def test_quitar_la_herramienta_apaga_su_luz(gavetas, placa_con_tira):
    obj, tira, _ = placa_con_tira
    obj.fuera = {5}
    gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'en_uso'})

    assert gavetas.Gavetas.marcar_herramienta(obj, None) is True
    assert obj.herr is None and tira[4] == gavetas.COLOR_APAGADO


def test_orden_solo_herramienta_no_toca_la_orden_en_curso(gavetas, placa_con_tira):
    obj, _, _ = placa_con_tira
    obj.objetivo = 3
    obj.fuera = {5}

    respuesta = gavetas.Gavetas._responder(
        obj, b'{"herramienta": {"led": 5, "modo": "en_uso"}}')

    assert respuesta['ok'] is True and obj.objetivo == 3 and obj.herr == 5


# ── Pitidito mientras falte algo por devolver ────────────────────────────────

def test_pitidito_mientras_falte_devolver_la_herramienta(gavetas, placa_con_tira, monkeypatch):
    _reloj_falso(monkeypatch, gavetas)
    obj, _, _ = placa_con_tira
    obj._avisar = lambda *a: None
    lanzados = []
    obj._lanzar = lambda patron: lanzados.append(patron)
    obj._patron = None
    obj.fuera = {5}
    gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'devolver'})

    gavetas.Gavetas._atender_aviso_devolucion(obj, 10_000)
    assert lanzados == [gavetas.PATRON_AVISO]
    # Hasta que pase el intervalo no vuelve a sonar.
    gavetas.Gavetas._atender_aviso_devolucion(obj, 10_500)
    assert len(lanzados) == 1
    gavetas.Gavetas._atender_aviso_devolucion(obj, 10_000 + gavetas.AVISO_DEVOLUCION_MS)
    assert len(lanzados) == 2


def test_pitidito_tambien_para_la_gaveta_del_terminal_pendiente_de_devolver(
        gavetas, placa_con_tira, monkeypatch):
    _reloj_falso(monkeypatch, gavetas)
    obj, _, _ = placa_con_tira
    lanzados = []
    obj._lanzar = lambda patron: lanzados.append(patron)
    obj._patron = None
    obj.objetivo = 3
    obj.fuera = {3}
    obj.esperando_devolucion = True

    gavetas.Gavetas._atender_aviso_devolucion(obj, 10_000)

    assert lanzados == [gavetas.PATRON_AVISO]


def test_sin_nada_pendiente_no_hay_pitidito(gavetas, placa_con_tira, monkeypatch):
    _reloj_falso(monkeypatch, gavetas)
    obj, _, _ = placa_con_tira
    lanzados = []
    obj._lanzar = lambda patron: lanzados.append(patron)
    obj._patron = None
    obj.fuera = {5}
    gavetas.Gavetas.marcar_herramienta(obj, {'led': 5, 'modo': 'en_uso'})

    gavetas.Gavetas._atender_aviso_devolucion(obj, 10_000)

    assert lanzados == []
    # Ni con la gaveta del terminal ya devuelta (dentro) aunque se siga esperando.
    obj.objetivo = 3
    obj.fuera = set()
    obj.esperando_devolucion = True
    gavetas.Gavetas._atender_aviso_devolucion(obj, 20_000)
    assert lanzados == []


# ── Bloques de entradas (un bloque por multiplexor) ──────────────────────────

class ExpansorBloque:
    """MCP23017 simulado con su direccion I2C, que es lo que fija el bloque."""
    def __init__(self, direccion, bits=0):
        self.direccion = direccion
        self.bits = bits

    def leer(self):
        return self.bits


class NeoPixelFalso(TiraFalsa):
    """El NeoPixel de MicroPython: se crea con (pin, n)."""
    creadas = []

    def __init__(self, pin, n):
        super().__init__(n)
        NeoPixelFalso.creadas.append(n)


def _placa_bloques(gavetas, monkeypatch, expansores, avisos=None):
    monkeypatch.setattr(gavetas.Gavetas, '_abrir_servidor', lambda self: None)
    monkeypatch.setattr(gavetas.Gavetas, '_avisar',
                        lambda self, *a: (avisos if avisos is not None else []).append(a))
    monkeypatch.setattr(gavetas, 'neopixel',
                        types.SimpleNamespace(NeoPixel=NeoPixelFalso))
    NeoPixelFalso.creadas = []
    n = 16 * len(expansores)
    return gavetas.Gavetas(expansores, NeoPixelFalso(None, n), None, 'test', led_pin=object())


def _bit(entrada):
    return 1 << (entrada - 1)


def test_bloques_leen_cada_led_de_su_entrada_y_descuentan_las_deshabilitadas(gavetas, monkeypatch):
    master = ExpansorBloque(0x20)
    slave1 = ExpansorBloque(0x21)
    avisos = []
    placa = _placa_bloques(gavetas, monkeypatch, [master, slave1], avisos)

    assert placa.configurar_micros({'bloques': [[3, 1], [16]]})
    assert placa.n_gavetas == 3
    # La tira se acorta a los LEDs que hay, y Admin se entera del total nuevo.
    assert len(placa.tira) == 3
    assert avisos[-1][2] == 'config'

    master.bits = _bit(3)
    assert placa._leer_micros() == {1}
    master.bits = _bit(1)
    assert placa._leer_micros() == {2}
    # La entrada 2 esta deshabilitada: aunque flote en alto, no es ninguna gaveta.
    master.bits = _bit(2)
    assert placa._leer_micros() == set()
    master.bits = 0
    slave1.bits = _bit(16)
    assert placa._leer_micros() == {3}
    assert placa.estado()['bloques'] == [[3, 1], [16]]


def test_el_bloque_lo_fija_la_direccion_no_el_orden_de_deteccion(gavetas, monkeypatch):
    """Si el slave 1 no esta, el slave 2 no le quita el sitio: sus LEDs siguen
    siendo los mismos y los del slave 1 salen como fallo de lectura."""
    master = ExpansorBloque(0x20)
    slave2 = ExpansorBloque(0x22, bits=_bit(5))
    placa = _placa_bloques(gavetas, monkeypatch, [master, slave2])

    placa.configurar_micros({'bloques': [[1, 2], [1, 2], [5]]})

    assert placa.n_gavetas == 5
    assert placa._leer_micros() == {5}
    assert placa.canales_error == {3, 4}


def test_sin_bloques_lee_como_siempre(gavetas, monkeypatch):
    """Un servidor viejo no manda 'bloques': 16 por expansor y entrada n = LED n."""
    master = ExpansorBloque(0x20)
    slave1 = ExpansorBloque(0x21, bits=_bit(2))
    placa = _placa_bloques(gavetas, monkeypatch, [master, slave1])

    placa.configurar_micros({'bloques': [[1]]})
    assert placa.n_gavetas == 1
    assert placa.configurar_micros({'invertir': False, 'ignorar': [], 'invertidos': []})
    assert placa.n_gavetas == 32
    assert len(placa.tira) == 32
    assert placa._leer_micros() == {18}


def test_reordenar_sin_cambiar_el_total_no_recrea_la_tira(gavetas, monkeypatch):
    placa = _placa_bloques(gavetas, monkeypatch, [ExpansorBloque(0x20)])
    placa.configurar_micros({'bloques': [[1, 2, 3]]})
    creadas = list(NeoPixelFalso.creadas)

    assert placa.configurar_micros({'bloques': [[3, 2, 1]]})
    assert NeoPixelFalso.creadas == creadas
    assert not placa.configurar_micros({'bloques': [[3, 2, 1]]})


def test_aprender_enciende_un_led_mas_alla_del_total_y_da_las_entradas_en_crudo(gavetas, monkeypatch):
    """El bloque que se aprende aun no tiene sus LEDs contados: la tira se
    alarga para poder encenderlo, y las entradas van sin mapa ni polaridad."""
    master = ExpansorBloque(0x20, bits=_bit(7))
    slave1 = ExpansorBloque(0x21, bits=0)
    placa = _placa_bloques(gavetas, monkeypatch, [master, slave1])
    placa.configurar_micros({'invertir': True, 'bloques': [[1, 2]]})

    respuesta = placa.ejecutar_test({'test_entradas': True, 'pixel': 4, 'color': [0, 120, 0]})

    assert respuesta['ok'] is True
    assert respuesta['entradas'] == [{'dir': 0x20, 'bits': _bit(7)}, {'dir': 0x21, 'bits': 0}]
    assert placa._en_prueba
    assert len(placa.tira) >= 4
    assert placa.tira[3] == (0, 120, 0)
    assert all(placa.tira[i] == (0, 0, 0) for i in range(len(placa.tira)) if i != 3)

    # Al acabar se apaga la tira entera, tambien lo que pasa del total.
    placa.ejecutar_test({'test_fin': True})
    assert all(placa.tira[i] == (0, 0, 0) for i in range(len(placa.tira)))


def test_aprender_solo_relee_sin_tocar_las_luces(gavetas, monkeypatch):
    master = ExpansorBloque(0x20)
    placa = _placa_bloques(gavetas, monkeypatch, [master])
    placa.ejecutar_test({'test_entradas': True, 'pixel': 2})
    escrituras = placa.tira.escrituras

    master.bits = _bit(9)
    respuesta = placa.ejecutar_test({'test_entradas': True})

    assert respuesta['entradas'] == [{'dir': 0x20, 'bits': _bit(9)}]
    assert placa.tira.escrituras == escrituras


def test_led_sin_sensor_existe_pero_no_se_lee_y_no_mueve_a_los_demas(gavetas, monkeypatch):
    """Entrada 0 = LED sin sensor: sigue en la tira y con su numero, sin leerse."""
    master = ExpansorBloque(0x20)
    slave1 = ExpansorBloque(0x21)
    placa = _placa_bloques(gavetas, monkeypatch, [master, slave1])

    assert placa.configurar_micros({'bloques': [[1, 2, 0, 4], [0, 1]]})
    assert placa.n_gavetas == 6
    assert len(placa.tira) == 6

    master.bits = 0xFFFF       # todo "fuera": los LEDs 3 y 5 no tienen sensor
    slave1.bits = 0xFFFF
    assert placa._leer_micros() == {1, 2, 4, 6}
    assert placa.canales_error == set()
    # Un servidor que mande basura no se carga los ceros ni pasa de 16.
    assert gavetas._bloques_de([[0, 0, 3, 3, 99]]) == [[0, 0, 3]]
    assert gavetas._bloques_de([[0] * 20]) == [[0] * 16]
