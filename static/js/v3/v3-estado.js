// v3-estado.js — Estado global de la vista V3 y arranque (DOMContentLoaded).
// Parte del antiguo main-v3.js (troceado sin cambios de código).
// Los ficheros v3-*.js comparten el ámbito global y se cargan en orden desde index-v3.html.

/**
 * Sistema de Engastado Automático V3.0
 * JavaScript Principal - Modo Avanzado
 */

// Operario identificado en esta sesión
let operarioActual = null;
let operarioLoginId = null;   // ID del login exclusivo en servidor (null si no hay)
let operarioTagUid = null;    // tarjeta NFC del operario (para confirmar en el carro)
let _latidoOperarioTimer = null;

// Caché para los modales de navegación
let _puestosCache = [];
let _maquinasCache = [];

// Variables globales V3
let bonoActual = null;
let proyectoActual = null;
let datosV3 = {};
let puestoSeleccionado = null;
let puestoBloqueadoPorRfid = false; // true si el puesto vino fijado por RFID o por el PC
let maquinaSeleccionada = null;
let terminalesAsignados = [];
let carrosDelBono = []; // Todos los carros del bono
let carroActualIndex = 0; // Índice del carro actual en proceso
let terminalActual = null; // Terminal en el que estamos trabajando
let terminalImagenActual = null; // Foto del terminal activo (data URL, null si no hay)
let terminalGavetaActual = null; // Gaveta/ubicación física del terminal activo (null si no hay)
let terminalesCompletados = []; // Lista de terminales ya completados
let terminalesEnProceso = []; // Lista de terminales con paquetes pendientes retomables (azul)
let terminalesEnEspera = []; // Lista de terminales cuyos pendientes son TODOS por bloqueo de otro puesto (naranja)
let paquetesActuales = []; // Paquetes del carro actual
let gruposEtiquetasCache = null; // Cache de grupos de etiquetas
let sesionActualId = null; // ID de la sesión activa de trabajo (bloqueo concurrente)
let herramientasDelPuesto = []; // Herramientas manuales censadas (RFID) en el puesto actual

// ── Push a pantalla ESP32 ────────────────────────────────────────────────────
// Se envia al MISMO servidor que sirve esta pagina (cadena vacia = ruta
// relativa). Es lo unico correcto: la pantalla sondea /api/esp32/current en el
// servidor que tenga configurado (ver HOST_IP en main_wifi.py), y push y
// sondeo tienen que caer en el mismo sitio para encontrarse.
//
// Antes esto era la URL fija de PythonAnywhere ("PA relay"), lo que funcionaba
// mientras la pantalla tambien vivia en PA: desde el servidor local los
// paquetes se escribian en PA y la pantalla, que ya sondeaba en local, no
// recibia nada nunca.
const _ESP32_PA = '';

// Último envío real (no "clear"): se repite cada minuto como latido para que
// el servidor sepa que este puesto sigue vivo. Sin latido, el servidor lo
// caduca en unos minutos y desaparece de la pantalla del carro.
let _esp32UltimoPayload = null;
let _esp32LatidoTimer = null;
const _ESP32_LATIDO_MS = 60000;

async function pushToESP32(data) {
    // Recordar el último estado para poder repetirlo como latido
    if (data && !data.clear) {
        _esp32UltimoPayload = data;
        _arrancarLatidoESP32();
    }
    try {
        await fetch(`${_ESP32_PA}/api/esp32/push`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
            signal: AbortSignal.timeout(3000)
        });
    } catch (_) { /* silencioso */ }
}

function _arrancarLatidoESP32() {
    if (_esp32LatidoTimer) return;
    _esp32LatidoTimer = setInterval(() => {
        if (!_esp32UltimoPayload) return;
        // Re-enviar tal cual: solo refresca la marca de tiempo en el servidor
        fetch(`${_ESP32_PA}/api/esp32/push`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(_esp32UltimoPayload),
            signal: AbortSignal.timeout(3000)
        }).catch(() => {});
    }, _ESP32_LATIDO_MS);
}

function _pararLatidoESP32() {
    if (_esp32LatidoTimer) {
        clearInterval(_esp32LatidoTimer);
        _esp32LatidoTimer = null;
    }
    _esp32UltimoPayload = null;
}

/**
 * Libera este puesto de la pantalla del carro (deja de aparecer en su lista).
 * El canal de la pantalla va indexado por puesto, así que el aviso de limpiar
 * TIENE que llevar puesto_id: sin él no borra nada y el puesto se queda
 * colgado como "en curso".
 */
function limpiarPantallaCarro(carro) {
    _pararLatidoESP32();
    pushToESP32({
        clear: true,
        carro: carro || '',
        puesto_id: (typeof puestoSeleccionado !== 'undefined' && puestoSeleccionado?.id) || '',
        operario: operarioActual || ''
    });
}
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Mostrar mensaje al operario (usa las clases .mensaje/.success/.error/.info/
 * .warning de static/css/style.css — no pintar el color a mano aquí).
 */
function mostrarMensaje(mensaje, tipo = 'info') {
    const elementoMensaje = document.getElementById('mensaje');
    if (!elementoMensaje) return;
    elementoMensaje.textContent = mensaje;
    elementoMensaje.className = `mensaje ${tipo}`;
    elementoMensaje.classList.remove('hidden');

    // Auto-ocultar después de 5 segundos
    setTimeout(() => {
        elementoMensaje.classList.add('hidden');
    }, 5000);
}

// ── Guardado del progreso del bono ───────────────────────────────────────────
// Devuelve true solo si el servidor confirma que lo ha guardado. Un fallo de
// red o un error del servidor se reintenta un par de veces antes de rendirse:
// quien llama decide qué decirle al operario, pero nunca "guardado" a ciegas.
async function guardarProgresoBono(sufijo, cuerpo, intentos = 3) {
    if (!bonoActual) return false;
    const url = `/api/bonos/${encodeURIComponent(bonoActual.nombre)}/progreso${sufijo}`;
    for (let i = 0; i < intentos; i++) {
        try {
            const r = await fetch(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(cuerpo)
            });
            const data = await r.json().catch(() => null);
            if (r.ok && data && data.success) return true;
            // Un 4xx es una decisión del servidor: repetirlo no la cambia
            if (r.status >= 400 && r.status < 500) return false;
            console.error('Progreso no guardado:', r.status, data);
        } catch (e) {
            console.error('Progreso no guardado (red):', e);
        }
        if (i < intentos - 1) await new Promise(res => setTimeout(res, 1000));
    }
    return false;
}

// ── Login exclusivo de operario ──────────────────────────────────────────────
// Latido periódico para que el servidor sepa que este operario sigue dentro.
// Si el login caducó (p.ej. el PC se quedó dormido), se intenta recuperar;
// si otro puesto ya entró con el mismo nombre, se expulsa a este.
function _iniciarLatidoOperario() {
    if (_latidoOperarioTimer) clearInterval(_latidoOperarioTimer);
    _latidoOperarioTimer = setInterval(async () => {
        if (!operarioLoginId) return;
        try {
            const r = await fetch('/api/operarios/login/latido', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ login_id: operarioLoginId })
            });
            const data = await r.json();
            if (data.success || !data.expirado) return;

            // El login caducó: intentar re-logearse con el mismo nombre
            const r2 = await fetch('/api/operarios/login', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ nombre: operarioActual })
            });
            const data2 = await r2.json();
            if (data2.success) {
                operarioLoginId = data2.login_id;
            } else {
                // Otro puesto entró con este operario mientras tanto
                clearInterval(_latidoOperarioTimer);
                _latidoOperarioTimer = null;
                operarioLoginId = null;
                alert(`Otro puesto ha entrado como ${operarioActual}. Vuelve a identificarte.`);
                location.reload();
            }
        } catch (_) { /* sin red: reintentará en el próximo latido */ }
    }, 45000);
}
// ─────────────────────────────────────────────────────────────────────────────

// Latido de la sesión de trabajo: mientras este puesto tenga paquetes
// reclamados, avisa cada minuto de que sigue aquí. Si el PC se apaga o pierde
// la red, el servidor deja de recibirlo y a los 10 minutos libera los paquetes
// (SesionTrabajoRepository.caducar_sesiones) en vez de dejarlos bloqueados.
setInterval(() => {
    if (!sesionActualId) return;
    fetch('/api/sesion/latido', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sesion_id: sesionActualId })
    }).catch(() => { /* sin red: lo intentará el siguiente */ });
}, 60000);

// Liberar la sesión si el operario cierra o refresca la pestaña
window.addEventListener('beforeunload', function() {
    if (operarioLoginId) {
        // Cerrar el login exclusivo del operario en el servidor
        navigator.sendBeacon('/api/operarios/logout',
            new Blob([JSON.stringify({ login_id: operarioLoginId })], { type: 'application/json' }));
    }
    if (sesionActualId) {
        // Blob con su tipo: un texto a secas sale como text/plain y el
        // servidor lo rechazaba, dejando los paquetes bloqueados.
        navigator.sendBeacon('/api/sesion/liberar',
            new Blob([JSON.stringify({ sesion_id: sesionActualId })], { type: 'application/json' }));
        // Limpiar tambien la pantalla ESP32 del carro en curso (sendBeacon
        // porque un fetch normal se cancela al cerrar la pestaña)
        const carro = (typeof carrosDelBono !== 'undefined' && carrosDelBono[carroActualIndex]?.carro) || '';
        navigator.sendBeacon(`${_ESP32_PA}/api/esp32/push`,
            new Blob([JSON.stringify({
                clear: true, carro,
                puesto_id: (typeof puestoSeleccionado !== 'undefined' && puestoSeleccionado?.id) || '',
                operario: operarioActual || ''
            })], { type: 'application/json' }));
    }
});

// Siempre pedir el operario al entrar (no recordar de sesiones anteriores) --
// SALVO que el gate de login global (ver app/auth.py) ya haya identificado a
// este operario para este navegador: en ese caso volver a pedir tarjeta aquí
// es una segunda identificación innecesaria (y encima el servidor la
// rechazaría, porque el operario ya figura "dentro" por el login del gate).
// Ver /api/sesion/operario en app/routes/operarios.py.
//
// El NFC del carro NO identifica para entrar al módulo (eso quedó solo para
// el lector RFID dedicado de la entrada, ver iniciar_deteccion_rfid, o la
// selección manual de abajo): sirve únicamente, ya dentro y en modo trabajo,
// para confirmar recogidas/devoluciones -- lo mismo que pulsar el botón de
// tu puesto (ver esp32/micropython/main_wifi.py).
function _arrancarModuloSinGate() {
    sessionStorage.removeItem('operario_actual');

    // RFID entry detection (lector dedicado en la entrada del puesto)
    if (typeof iniciar_deteccion_rfid === 'function') iniciar_deteccion_rfid();
}

// Segunda ventana de engastado en este PC (v3-ventanas.js): la sesión del
// navegador es del operario de la otra ventana. Aquí solo se entra con la
// tarjeta del operario que se pone delante; sin lista manual, que dejaría
// entrar con cualquier nombre. El lector sigue escuchando sin límite de tiempo:
// el segundo operario puede tardar en llegar.
function _arrancarSegundaVentana(nombreOtro) {
    sessionStorage.removeItem('operario_actual');

    const aviso = document.getElementById('aviso-segunda-ventana');
    if (aviso) {
        aviso.textContent = '';
        const linea1 = document.createElement('div');
        linea1.append('👥 En la otra ventana de este equipo está trabajando ');
        const nombre = document.createElement('strong');
        nombre.textContent = nombreOtro;
        linea1.append(nombre, '.');
        const linea2 = document.createElement('div');
        linea2.style.marginTop = '4px';
        linea2.append('Para trabajar a la vez con otra máquina, ');
        const tarjeta = document.createElement('strong');
        tarjeta.textContent = 'pasa tu tarjeta por el lector del puesto';
        linea2.append(tarjeta, '.');
        const linea3 = document.createElement('div');
        linea3.style.cssText = 'font-size:.85em;margin-top:6px;color:#0369a1;';
        linea3.textContent = `Si eres ${nombreOtro}, sigue en tu ventana: no se puede estar en las dos.`;
        aviso.append(linea1, linea2, linea3);
        aviso.style.display = '';
    }
    const manual = document.getElementById('login-manual');
    if (manual) manual.style.display = 'none';

    if (typeof iniciar_deteccion_rfid === 'function') iniciar_deteccion_rfid({ sinLimite: true });
}

document.addEventListener('DOMContentLoaded', function() {
    if (typeof initCableColors === 'function') initCableColors();

    // Cargar lista de operarios en el select (respaldo manual)
    fetch('/api/operarios')
        .then(r => r.json())
        .then(data => {
            const sel = document.getElementById('input-operario');
            if (sel && data.operarios) {
                data.operarios.filter(o => o.activo).forEach(o => {
                    const opt = document.createElement('option');
                    opt.value = o.nombre;
                    opt.textContent = o.nombre;
                    sel.appendChild(opt);
                });
            }
        })
        .catch(() => {}); // silencioso si falla

    fetch('/api/sesion/operario')
        .then(r => r.json())
        .then(async d => {
            if (d.success && d.operario_nombre && d.login_id) {
                // La sesión es del navegador, no de la ventana: si otra ventana
                // de este PC ya trabaja con ese operario, esta es la de un
                // segundo operario y tiene que pasar SU tarjeta. Si no, el
                // report le apuntaría al primero el trabajo de los dos.
                const otra = await VentanasV3.reclamarLogin(d.login_id);
                if (otra) {
                    VentanasV3.marcarSesionAjena(d.login_id);
                    _arrancarSegundaVentana(otra.operario || d.operario_nombre);
                    return;
                }
                // Ya identificado por el gate: reutilizar esa identidad,
                // sin volver a pedir tarjeta.
                sessionStorage.setItem('operario_actual', d.operario_nombre);
                operarioLoginId = d.login_id;
                _iniciarLatidoOperario();
                _activarOperario(d.operario_nombre);
            } else {
                _arrancarModuloSinGate();
            }
        })
        .catch(() => { _arrancarModuloSinGate(); });

    // Event listener para código de bono
    const codigoBonoInput = document.getElementById('codigo-bono');
    if (codigoBonoInput) {
        codigoBonoInput.addEventListener('keypress', function(e) {
            if (e.key === 'Enter') {
                e.preventDefault();
                cargarBono();
            }
        });
    }
});

