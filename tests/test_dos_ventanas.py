"""
Dos operarios en el mismo PC de puesto, cada uno en su ventana de engastado.

Se vio en AMP: dos ventanas lado a lado, una máquina cada operario, el mismo
bono. La segunda ventana entraba sola con la sesión del navegador (la del
primer operario) y el report le apuntaba a él el trabajo de los dos. El reparto
entre ventanas está en static/js/v3/v3-ventanas.js; aquí se vigila lo que le
toca al servidor y que las piezas del JS sigan enganchadas.
"""
import json
import os
import shutil
import subprocess
import threading
from datetime import datetime, timedelta
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import text

from app.routes.base import db
from conftest import admin_de

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LECTOR = 'a1b2c3d4e5f6'


def _leer(ruta):
    with open(os.path.join(RAIZ, ruta), encoding='utf-8') as f:
        return f.read()


def _sql(sentencia, **parametros):
    with db.engine.begin() as conn:
        conn.execute(text(sentencia), parametros)


@pytest.fixture
def puesto_amp(app, client):
    """Puesto con su lector y dos operarios con tarjeta, como AMP."""
    admin = admin_de(client)
    assert admin.post(f'/api/esp32/rfid/devices/{LECTOR}',
                      json={'puesto_id': 'puesto_001'}).get_json()['success']
    for nombre, tag in (('FELIPE', 'F0F0F0F0'), ('ANA', 'A0A0A0A0')):
        op = admin.post('/api/operarios', json={'nombre': nombre}).get_json()['operario']
        admin.put(f"/api/operarios/{op['id']}", json={'tag_uid': tag})
    return app


def _tarjeta(client, tag):
    r = client.post('/api/puestos/engastado_v3/entrada', json={'tag_uid': tag, 'device_id': LECTOR})
    assert r.status_code == 200, r.get_json()
    return r.get_json()['login_id']


def _activos(client):
    return {l['operario']: l['id'] for l in client.get('/api/operarios/logins').get_json()['logins']}


# ==================== Salir: solo lo de esta ventana ====================

def test_dos_operarios_en_el_mismo_puesto_tienen_cada_uno_su_login(puesto_amp, client):
    felipe = _tarjeta(client, 'F0F0F0F0')
    ana = _tarjeta(client, 'A0A0A0A0')
    assert felipe != ana
    logins = client.get('/api/operarios/logins?puesto_id=puesto_001').get_json()['logins']
    assert {l['operario'] for l in logins} == {'FELIPE', 'ANA'}


def test_salir_de_la_segunda_ventana_no_echa_al_de_la_primera(puesto_amp, client):
    """La sesión del navegador es de FELIPE (primera ventana); ANA sale de la suya."""
    felipe = _tarjeta(client, 'F0F0F0F0')
    client.post('/api/sesion/operario/adoptar', json={'login_id': felipe})
    ana = _tarjeta(client, 'A0A0A0A0')

    client.post('/api/sesion/operario/salir', json={'login_id': ana, 'solo_esta_ventana': True})

    assert _activos(client) == {'FELIPE': felipe}
    sesion = client.get('/api/sesion/operario').get_json()
    assert sesion['operario_nombre'] == 'FELIPE' and sesion['login_id'] == felipe


def test_salir_de_una_ventana_sin_operario_no_toca_nada(puesto_amp, client):
    """Segunda ventana esperando tarjeta: cerrarla no puede echar a FELIPE."""
    felipe = _tarjeta(client, 'F0F0F0F0')
    client.post('/api/sesion/operario/adoptar', json={'login_id': felipe})

    client.post('/api/sesion/operario/salir', json={'login_id': '', 'solo_esta_ventana': True})

    assert _activos(client) == {'FELIPE': felipe}
    assert client.get('/api/sesion/operario').get_json()['login_id'] == felipe


def test_salir_de_la_ventana_duena_de_la_sesion_cierra_todo_como_siempre(puesto_amp, client):
    felipe = _tarjeta(client, 'F0F0F0F0')
    client.post('/api/sesion/operario/adoptar', json={'login_id': felipe})
    ana = _tarjeta(client, 'A0A0A0A0')

    client.post('/api/sesion/operario/salir', json={'login_id': felipe, 'solo_esta_ventana': True})

    # FELIPE fuera, del servidor y del navegador (el siguiente pasará tarjeta);
    # ANA sigue trabajando en su ventana.
    assert _activos(client) == {'ANA': ana}
    assert client.get('/api/sesion/operario').get_json()['login_id'] is None


def test_salir_sin_cuerpo_sigue_siendo_la_salida_de_siempre(puesto_amp, client):
    """Mangueras, manguitos y una sola ventana de engastado: sin cambios."""
    felipe = _tarjeta(client, 'F0F0F0F0')
    client.post('/api/sesion/operario/adoptar', json={'login_id': felipe})
    client.post('/api/sesion/operario/salir')
    assert _activos(client) == {}
    assert client.get('/api/sesion/operario').get_json()['login_id'] is None


# ==================== Report: cada carro con su operario ====================

def test_mismo_bono_dos_operarios_cada_carro_con_el_suyo(puesto_amp, client):
    bono = 'BONO_DOS_VENTANAS'
    r1 = client.post(f'/api/bonos/{bono}/progreso',
                     json={'terminal': 'T_ROJA', 'carro': 1, 'operario': 'FELIPE'})
    r2 = client.post(f'/api/bonos/{bono}/progreso',
                     json={'terminal': 'T_AMARILLA', 'carro': 1, 'operario': 'ANA'})
    assert r1.get_json()['success'] and r2.get_json()['success']

    progreso = client.get(f'/api/bonos/{bono}/progreso').get_json()
    datos = progreso.get('progreso', progreso)
    assert datos['T_ROJA']['carros_registro']['1']['operario'] == 'FELIPE'
    assert datos['T_AMARILLA']['carros_registro']['1']['operario'] == 'ANA'


# ==================== Lector del puesto: dos lecturas seguidas ====================

@pytest.fixture
def dos_maquinas(puesto_amp):
    with puesto_amp.app_context():
        _sql("INSERT INTO maquinas (id, puesto_id, nombre, tipo_operacion, tag_uid) "
             "VALUES ('roja', 'puesto_001', 'AMP ROJA', 'MANUAL', 'E1E1E1E1')")
        _sql("INSERT INTO maquinas (id, puesto_id, nombre, tipo_operacion, tag_uid) "
             "VALUES ('amarilla', 'puesto_001', 'AMP AMARILLOS', 'MANUAL', 'E2E2E2E2')")
    return puesto_amp


def _leida(client, since=None):
    q = {'since': since} if since else {}
    return client.get('/api/puestos/puesto_001/maquina-leida', query_string=q).get_json()


def test_dos_maquinas_pasadas_seguidas_llegan_las_dos(dos_maquinas, client):
    """Con solo la última, la de AMARILLOS pisaba a la de ROJA antes de que la
    ventana que esperaba ROJA llegara a verla."""
    inicio = _leida(client)['ahora']
    for tag in ('E1E1E1E1', 'E2E2E2E2'):
        r = client.post('/api/puestos/engastado_v3/entrada', json={'tag_uid': tag, 'device_id': LECTOR})
        assert r.status_code == 200

    primera = _leida(client, inicio)['lectura']
    assert primera['maquina']['id'] == 'roja'
    segunda = _leida(client, primera['ts'])['lectura']
    assert segunda['maquina']['id'] == 'amarilla'
    assert _leida(client, segunda['ts'])['lectura'] is None


def test_lecturas_recientes_tienen_tope(dos_maquinas, client):
    from app.routes.maquinas_rfid import LECTURAS_RECIENTES, _lecturas_file
    for _ in range(LECTURAS_RECIENTES + 5):
        client.post('/api/puestos/engastado_v3/entrada', json={'tag_uid': 'E1E1E1E1', 'device_id': LECTOR})
    with dos_maquinas.test_request_context():
        with open(_lecturas_file(), encoding='utf-8') as f:
            guardado = json.load(f)['puesto_001']
    assert len(guardado['recientes']) == LECTURAS_RECIENTES
    # La última sigue arriba, como la lee calibración
    assert guardado['maquina_id'] == 'roja' and guardado['ts'] == guardado['recientes'][-1]['ts']


def test_formato_antiguo_de_lecturas_sigue_valiendo(dos_maquinas, client):
    """Un fichero escrito antes del cambio (solo la última) no rompe nada."""
    from app.routes.maquinas_rfid import _lecturas_file
    inicio = (datetime.now() - timedelta(seconds=5)).isoformat()
    with dos_maquinas.test_request_context():
        with open(_lecturas_file(), 'w', encoding='utf-8') as f:
            json.dump({'puesto_001': {'maquina_id': 'roja', 'ts': datetime.now().isoformat()}}, f)
    assert _leida(client, inicio)['lectura']['maquina']['id'] == 'roja'
    # Y la siguiente lectura la conserva entre las recientes
    client.post('/api/puestos/engastado_v3/entrada', json={'tag_uid': 'E2E2E2E2', 'device_id': LECTOR})
    assert _leida(client, inicio)['lectura']['maquina']['id'] == 'roja'


def test_devolucion_de_calibracion_vale_aunque_luego_pasen_otra(dos_maquinas, client):
    """El operario de la otra ventana pasa su máquina justo después: la
    lectura de la original no se pierde."""
    from app.routes.calibracion import _lectura_valida
    since = (datetime.now() - timedelta(seconds=1)).isoformat()
    for tag in ('E1E1E1E1', 'E2E2E2E2'):
        client.post('/api/puestos/engastado_v3/entrada', json={'tag_uid': tag, 'device_id': LECTOR})
    with dos_maquinas.test_request_context():
        assert _lectura_valida('roja', 'puesto_001', since)
        assert _lectura_valida('amarilla', 'puesto_001', since)
        # Una lectura de antes de empezar a esperar sigue sin valer
        assert not _lectura_valida('roja', 'puesto_001', datetime.now().isoformat())


# ==================== El JS sigue enganchado ====================

def test_v3_carga_el_reparto_de_ventanas_antes_que_el_resto():
    html = _leer('templates/index-v3.html')
    assert 'js/v3/v3-ventanas.js' in html
    assert html.index('js/v3/v3-ventanas.js') < html.index('js/v3/v3-estado.js')
    assert 'id="aviso-segunda-ventana"' in html


def test_la_segunda_ventana_no_hereda_la_sesion_del_navegador():
    js = _leer('static/js/v3/v3-estado.js')
    arranque = js[js.index("fetch('/api/sesion/operario')"):]
    assert arranque.index('VentanasV3.reclamarLogin(d.login_id)') < arranque.index('_activarOperario(d.operario_nombre)')
    assert '_arrancarSegundaVentana' in arranque


def test_la_tarjeta_de_la_otra_ventana_no_se_adopta():
    js = _leer('static/js/v3/v3-rfid-entrada.js')
    deteccion = js[js.index('function iniciar_deteccion_rfid'):js.index('function mostrar_rfid_confirmado')]
    assert deteccion.index('VentanasV3.reclamarLogin(login.id)') < deteccion.index('mostrar_rfid_confirmado(')
    # La segunda ventana no tiene lista manual: no puede dejar de escuchar
    assert 'sinLimite' in deteccion


def test_las_salidas_de_v3_solo_cierran_lo_de_su_ventana():
    assert 'VentanasV3.cuerpoSalida()' in _leer('static/js/shared/salir-modulo.js')
    modales = _leer('static/js/v3/v3-modales.js')
    salir = modales[modales.index('async function salirEngastadoV3'):]
    salir = salir[:salir.index("window.location.href")]
    assert 'VentanasV3.cuerpoSalida()' in salir
    assert salir.index('VentanasV3.cuerpoSalida()') < salir.index('operarioLoginId = null')


def test_la_misma_maquina_no_entra_en_dos_ventanas():
    modales = _leer('static/js/v3/v3-modales.js')
    continuar = modales[modales.index('async function continuarConMaquina'):]
    assert continuar.index('avisarMaquinaDeOtraVentana(maquina)') < continuar.index('maquinaSeleccionada = maquina')
    abrir = modales[modales.index('async function abrirModalMaquina'):]
    assert abrir.index('VentanasV3.soltarMaquina()') < abrir.index('iniciarEscuchaMaquina(')
    seleccion = _leer('static/js/v3/v3-seleccion.js')
    sel = seleccion[seleccion.index('async function seleccionarMaquina'):]
    assert sel.index('avisarMaquinaDeOtraVentana(maquina)') < sel.index('maquinaSeleccionada = maquina')


def test_la_lectura_de_la_maquina_de_la_otra_ventana_se_ignora():
    js = _leer('static/js/v3/v3-maquina-rfid.js')
    escucha = js[js.index('async function iniciarEscuchaMaquina'):]
    assert escucha.index('VentanasV3.maquinaEnOtra(maquina.id)') < escucha.index('continuarConMaquina(maquina, true)')
    espera = js[js.index('function _esperarLecturaMaquina'):js.index('function pararEscuchaMaquina')]
    assert espera.index('VentanasV3.maquinaEnOtra(') < espera.index('Esa herramienta es')


def test_el_pick_to_light_es_de_una_ventana_a_la_vez():
    js = _leer('static/js/v3/v3-gavetas.js')
    encender = js[js.index('async function encenderGavetaTerminal'):js.index('async function destellarGaveta')]
    assert encender.index('VentanasV3.reclamarPtl(') < encender.index("fetch('/api/pick-to-light/encender'")
    assert 'VentanasV3.finReservaPtl()' in encender
    apagar = js[js.index('async function apagarGavetas'):js.index('async function esperarRecogidaGaveta')]
    assert apagar.index('VentanasV3.ptlEnOtra(') < apagar.index("fetch('/api/pick-to-light/apagar'")


# ==================== El reparto, en un navegador de verdad ====================

_EDGE = r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'

_VENTANA = """<!DOCTYPE html><html><body>
<div id="modal-maquina" class="hidden"></div>
<script>
let operarioActual = null, operarioLoginId = null, maquinaSeleccionada = null;
let puestoSeleccionado = { id: 'p1' };
let gavetaLuzActual = null, herramientaEnUso = null;
function _hayPtlPendiente() { return !!(herramientaEnUso || (gavetaLuzActual && (gavetaLuzActual.activo || gavetaLuzActual.pendiente))); }
window.fijar = function (k, v) {
  if (k === 'operarioActual') operarioActual = v;
  if (k === 'operarioLoginId') operarioLoginId = v;
  if (k === 'maquinaSeleccionada') maquinaSeleccionada = v;
  if (k === 'gavetaLuzActual') gavetaLuzActual = v;
};
</script>
<script src="v3-ventanas.js"></script>
<script>window.V = VentanasV3;</script>
</body></html>"""

_PRUEBA = """<!DOCTYPE html><html><body>
<iframe id="a" src="ventana.html"></iframe><iframe id="b" src="ventana.html"></iframe>
<script>
const res = [];
const ok = (c, m) => res.push((c ? 'OK ' : 'FALLO ') + m);
const espera = ms => new Promise(r => setTimeout(r, ms));
window.onload = async () => {
  try {
    const A = document.getElementById('a').contentWindow, B = document.getElementById('b').contentWindow;
    await espera(500);
    A.fijar('operarioActual', 'FELIPE');
    ok((await A.V.reclamarLogin('L1')) === null, 'A coge el login de la sesion');
    A.fijar('operarioLoginId', 'L1');
    let r = await B.V.reclamarLogin('L1');
    ok(r && r.operario === 'FELIPE', 'B no hereda el login de A');
    ok((await B.V.reclamarLogin('L2')) === null, 'B coge su propio login');
    ok((await A.V.reclamarLogin('L2')) !== null, 'login recien reclamado por B ya es de B');
    B.fijar('operarioActual', 'ANA'); B.fijar('operarioLoginId', 'L2');
    ok((await A.V.reclamarMaquina('M1')) === null, 'A elige ROJA');
    ok((await B.V.reclamarMaquina('M1')) !== null, 'B no puede elegir ROJA');
    ok((await B.V.maquinaEnOtra('M1')) !== null, 'lectura de ROJA es de la otra ventana');
    A.V.soltarMaquina();
    ok((await B.V.reclamarMaquina('M1')) === null, 'A vuelve a la lista: ROJA libre');
    B.V.soltarMaquina();
    const [ra, rb] = await Promise.all([A.V.reclamarMaquina('M2'), B.V.reclamarMaquina('M2')]);
    ok((ra === null) !== (rb === null), 'misma maquina a la vez: exactamente una');
    const [la, lb] = await Promise.all([A.V.reclamarLogin('L9'), B.V.reclamarLogin('L9')]);
    ok((la === null) !== (lb === null), 'misma tarjeta a la vez: exactamente una');
    ok((await A.V.reclamarPtl('p1')) === null, 'A reserva la luz');
    ok((await B.V.reclamarPtl('p1')) !== null, 'B no enciende mientras A enciende');
    A.fijar('gavetaLuzActual', { activo: true }); A.V.finReservaPtl();
    ok((await B.V.ptlEnOtra('p1')) !== null, 'con la gaveta de A encendida, B no apaga');
    A.fijar('gavetaLuzActual', null);
    ok((await B.V.reclamarPtl('p1')) === null, 'A apaga: B ya puede encender');
    B.fijar('operarioLoginId', null); B.V.marcarSesionAjena('L1');
    ok(JSON.stringify(B.V.cuerpoSalida()) === '{"login_id":"","solo_esta_ventana":true}', 'salida de B sin login');
    document.getElementById('b').remove();
    ok((await A.V.otras()).length === 0, 'B cerrada: A queda sola');
  } catch (e) { res.push('FALLO excepcion ' + e); }
  fetch('/resultado', { method: 'POST', body: res.join('\\n') });
};
</script></body></html>"""


@pytest.mark.skipif(not os.path.exists(_EDGE), reason='sin Microsoft Edge en este equipo')
def test_reparto_entre_dos_ventanas_en_edge(tmp_path):
    """v3-ventanas.js con dos ventanas de verdad (dos iframes del mismo origen,
    el mismo BroadcastChannel), en Edge sin pantalla."""
    web = tmp_path / 'web'
    web.mkdir()
    shutil.copy(os.path.join(RAIZ, 'static', 'js', 'v3', 'v3-ventanas.js'), web)
    (web / 'ventana.html').write_text(_VENTANA, encoding='utf-8')
    (web / 'prueba.html').write_text(_PRUEBA, encoding='utf-8')
    resultado = {}
    llegado = threading.Event()

    class Manejador(SimpleHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get('Content-Length') or 0)
            resultado['texto'] = self.rfile.read(n).decode('utf-8')
            self.send_response(200)
            self.end_headers()
            llegado.set()

        def log_message(self, *a):
            pass

    servidor = ThreadingHTTPServer(('127.0.0.1', 0), partial(Manejador, directory=str(web)))
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    edge = subprocess.Popen([_EDGE, '--headless=new', '--disable-gpu', '--no-first-run',
                             f'--user-data-dir={tmp_path / "perfil"}',
                             f'http://127.0.0.1:{servidor.server_address[1]}/prueba.html'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert llegado.wait(40), 'Edge no ha devuelto el resultado'
    finally:
        edge.kill()
        servidor.shutdown()
    lineas = resultado['texto'].splitlines()
    assert lineas and all(l.startswith('OK ') for l in lineas), '\n'.join(lineas)
    assert len(lineas) == 16
