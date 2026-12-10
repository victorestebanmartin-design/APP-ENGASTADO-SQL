/**
 * RFID Entry System for Engastado V3
 * Handles automatic operario login via RFID card scan at workstation entrance
 *
 * El sondeo en si (esperar a que aparezca un login nuevo en
 * /api/operarios/logins) vive en static/js/shared/rfid-login.js, compartido
 * con la pantalla de login global (templates/login_operario.html). Este
 * fichero solo decide QUE HACER cuando aparece: activar el operario dentro
 * del asistente de V3, sin filtrar por puesto (comportamiento historico,
 * pensado para un solo puesto sondeando a la vez dentro de este modulo).
 */

let _detenerSondeoRfidV3 = null;
let _rfidEstadoTimer = null;
let _rfidEstadoSince = '';
let _rfidPuestoPcId = null;
let _rfidEstadoInicializado = false;

/**
 * Initialize RFID entry detection
 * Poll /api/operarios/logins to detect automatic RFID-triggered logins
 */
function iniciar_deteccion_rfid(opciones) {
    console.log('[RFID] Iniciando detección de entrada RFID...');
    // 'sinLimite': segunda ventana en este PC (v3-estado.js:_arrancarSegundaVentana).
    // Ahí no hay lista manual, así que el lector no puede dejar de escuchar a
    // los 30 s: el segundo operario puede tardar en llegar al puesto.
    const sinLimite = !!(opciones && opciones.sinLimite);

    const arrancar = (pollUrl) => {
        _detenerSondeoRfidV3 = iniciarDeteccionRfid(pollUrl, async (login) => {
            // Un login que ya usa otra ventana de este PC no es un operario
            // nuevo para esta (v3-ventanas.js): se sigue escuchando.
            const otra = await VentanasV3.reclamarLogin(login.id);
            if (otra) {
                console.log(`[RFID] ${login.operario} ya trabaja en la otra ventana de este equipo`);
                _avisoTarjetaDeOtraVentana(login.operario);
                arrancar(pollUrl);
                return;
            }
            const puestoNombre = login.puesto_nombre || null;
            console.log(`[RFID] ✓ Operario detectado: ${login.operario}` +
                (puestoNombre ? ` (puesto: ${puestoNombre})` : ''));
            mostrar_rfid_confirmado(login.operario, login.id, login.puesto_id || null, puestoNombre);
        }, sinLimite ? {} : {
            timeoutMs: 30000,
            onTimeout: () => {
                console.log('[RFID] Polling timeout - RFID reader may not be connected');
                mostrar_rfid_timeout();
            }
        });
    };

    fetch('/api/puesto/pc')
        .then(r => r.json())
        .then(d => {
            const puestoId = d && d.success ? (d.puesto_id || null) : null;
            _rfidPuestoPcId = puestoId;
            _iniciarSondeoEstadoRfid();
            arrancar(puestoId
                ? `/api/operarios/logins?puesto_id=${encodeURIComponent(puestoId)}`
                : '/api/operarios/logins');
        })
        .catch(() => {
            _rfidPuestoPcId = null;
            _iniciarSondeoEstadoRfid();
            arrancar('/api/operarios/logins');
        });
}

function _avisoTarjetaDeOtraVentana(nombre) {
    const rfidMsgDiv = document.getElementById('rfid-entrada-msg');
    if (!rfidMsgDiv) return;
    rfidMsgDiv.textContent = `⚠ ${nombre} ya está trabajando en la otra ventana de este equipo. `
                           + 'Aquí tiene que pasar la tarjeta otro operario.';
    rfidMsgDiv.style.color = '#b45309';
}

/**
 * Display successful RFID card detection
 */
function mostrar_rfid_confirmado(operarioNombre, loginId, puestoId, puestoNombre) {
    const rfidMsgDiv = document.getElementById('rfid-entrada-msg');
    if (rfidMsgDiv) {
        rfidMsgDiv.innerHTML = `✓ Operario: <strong>${operarioNombre}</strong>` +
            (puestoNombre ? `<br><small>Puesto: ${puestoNombre}</small>` : '');
        rfidMsgDiv.style.color = '#10b981';  // Green
        rfidMsgDiv.style.fontSize = '1.2em';
    }

    // Auto-populate operario (y puesto, si el lector lo tiene asignado) en
    // estado global: lo usan v3-seleccion.js/v3-modales.js para saltarse
    // pasos manuales del asistente.
    window.RFID_OPERARIO_NOMBRE = operarioNombre;
    window.RFID_LOGIN_ID = loginId;
    window.RFID_PUESTO_ID = puestoId;
    window.RFID_PUESTO_NOMBRE = puestoNombre;

    // Trigger automatic login flow (skip the manual selection modal)
    setTimeout(() => {
        procesar_login_rfid(operarioNombre, loginId);
    }, 800);
}

/**
 * Display RFID reader timeout (not connected or no scan)
 */
function mostrar_rfid_timeout() {
    const rfidMsgDiv = document.getElementById('rfid-entrada-msg');
    if (rfidMsgDiv) {
        rfidMsgDiv.innerHTML = '⚠ Lector RFID no disponible';
        rfidMsgDiv.style.color = '#f59e0b';  // Amber
    }
}

function _render_estado_rfid(evento) {
    if (!evento) return;
    if (evento.estado === 'ok') {
        // La tarjeta de quien ya trabaja en la otra ventana de este PC: el
        // servidor reutiliza su login y aquí no aparece nada nuevo. Sin este
        // aviso la ventana se queda muda y parece que el lector no lee.
        if (!operarioActual && evento.error_code === 'OK_REUSED' && evento.operario_nombre) {
            VentanasV3.otras().then(otras => {
                if (!operarioActual && otras.some(o => o.operario === evento.operario_nombre)) {
                    _avisoTarjetaDeOtraVentana(evento.operario_nombre);
                }
            });
        }
        return;
    }
    const rfidMsgDiv = document.getElementById('rfid-entrada-msg');
    if (!rfidMsgDiv) return;

    const base = evento.motivo || 'No se pudo procesar la tarjeta.';
    // El consejo ("contacta con el administrador", "vuelve a pasar la
    // tarjeta") es la mitad util del mensaje: sin el, el operario sabe que no
    // entra pero no que hacer. Ya viaja en el evento; aqui solo se pinta.
    const consejo = evento.consejo
        ? `<div style="font-size:.8em;color:#64748b;margin-top:6px;">${evento.consejo}</div>`
        : '';
    if (evento.estado === 'rechazo') {
        rfidMsgDiv.innerHTML = `✗ ${base}${consejo}`;
        rfidMsgDiv.style.color = '#dc2626';
    } else {
        rfidMsgDiv.innerHTML = `⚠ ${base}${consejo}`;
        rfidMsgDiv.style.color = '#b45309';
    }

    setTimeout(() => {
        if (!operarioActual) {
            rfidMsgDiv.innerHTML = 'Escanea tu tarjeta RFID en la entrada…';
            rfidMsgDiv.style.color = '#334155';
        }
    }, 7000);
}

function _iniciarSondeoEstadoRfid() {
    _pararSondeoEstadoRfid();
    _rfidEstadoTimer = setInterval(async () => {
        try {
            const q = new URLSearchParams();
            if (_rfidPuestoPcId) q.set('puesto_id', _rfidPuestoPcId);
            if (_rfidEstadoSince) q.set('since', _rfidEstadoSince);
            const resp = await fetch(`/api/rfid/entrada/estado?${q.toString()}`);
            const data = await resp.json();
            const ev = data && data.success ? data.evento : null;
            if (ev && ev.ts) {
                if (!_rfidEstadoInicializado) {
                    _rfidEstadoInicializado = true;
                    _rfidEstadoSince = ev.ts;
                    return;
                }
                _rfidEstadoSince = ev.ts;
                _render_estado_rfid(ev);
            }
        } catch (_) {
            // Silencioso: no romper el flujo principal de login.
        }
    }, 750);   // mismo ritmo que el sondeo de logins: el servidor ni se entera
}

function _pararSondeoEstadoRfid() {
    if (_rfidEstadoTimer) {
        clearInterval(_rfidEstadoTimer);
        _rfidEstadoTimer = null;
    }
}

/**
 * Process automatic RFID login: hooks into the SAME globals/functions the
 * manual login uses (operarioActual, operarioLoginId, _activarOperario,
 * _iniciarLatidoOperario en v3-estado.js/v3-modales.js) para que el latido
 * de sesion, el badge y el resto del flujo funcionen exactamente igual que
 * con un login manual.
 */
function procesar_login_rfid(operarioNombre, loginId) {
    console.log(`[RFID] Procesando login de ${operarioNombre} (${loginId})`);

    operarioLoginId = loginId;
    if (typeof _iniciarLatidoOperario === 'function') _iniciarLatidoOperario();

    sessionStorage.setItem('operario_actual', operarioNombre);

    if (typeof _activarOperario === 'function') {
        _activarOperario(operarioNombre);  // oculta modal-operario, badge, abre modal-bono
    }

    if (window.RFID_PUESTO_NOMBRE) {
        const subtitulo = document.getElementById('modal-bono-subtitulo');
        if (subtitulo) subtitulo.textContent += ` · Puesto: ${window.RFID_PUESTO_NOMBRE}`;
    }
}

/**
 * Stop RFID polling (call when user manually closes modal or logs out)
 */
function detener_deteccion_rfid() {
    if (_detenerSondeoRfidV3) {
        _detenerSondeoRfidV3();
        _detenerSondeoRfidV3 = null;
        console.log('[RFID] Detección de RFID detenida');
    }
    _pararSondeoEstadoRfid();
}
