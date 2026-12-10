// v3-maquina-rfid.js — Identificar la máquina con la que se engasta.
//
// Lo que se decide aquí acaba en el report (carros_registro): qué máquina hizo
// cada carro y cómo se supo. En un puesto con lector hay dos caminos:
//   - Pasar la máquina mientras se ve la lista la elige directamente, aunque sea
//     de otro puesto: las manuales son móviles.
//   - Tocar una manual con etiqueta pide pasarla antes de seguir.
// Las fijas (automáticas y semi) se eligen en pantalla, como siempre.
//
// Igual que el pick-to-light, esto no puede dejar a nadie sin trabajar: sin
// lector o con la placa muda no se pide nada, y la espera siempre trae
// «Continuar sin confirmar», que queda escrito en el report.

const MAQUINA_SONDEO_MS = 750;

// 'rfid' (leída), 'pantalla' (elegida sin lectura), 'sin_confirmar' (se pidió
// la lectura y se saltó) o 'sustituta' (la original está en calibración; esto
// lo decide el servidor). Ver _maquina_para_registro en app/routes/progreso.py.
let maquinaOrigen = 'pantalla';

// Máquina ya leída por este operario: volver a ella tras acabar un terminal no
// la pide otra vez, que la tiene en la mano.
let _maquinaLeida = null;

let _escuchaMaquinaTimer = null;
// Sube al parar: una escucha que aún esperaba su primera respuesta no arranca.
// Si arrancara con el panel de espera abierto, una lectura se atendería dos veces.
let _escuchaMaquinaId = 0;


/** Lo que hay que añadir a cada guardado de progreso. */
function datosMaquinaProgreso() {
    if (!maquinaSeleccionada) return {};
    return { maquina_id: maquinaSeleccionada.id, maquina_origen: maquinaOrigen };
}


async function _consultarMaquinaLeida(since) {
    const q = since ? '?since=' + encodeURIComponent(since) : '';
    const r = await fetch(`/api/puestos/${encodeURIComponent(puestoSeleccionado.id)}/maquina-leida${q}`);
    const d = await r.json();
    return d && d.success ? d : null;
}


function _textoMaquina(maquina) {
    return maquina.matricula ? `${maquina.nombre} (${maquina.matricula})` : maquina.nombre;
}


function _apuntarMaquinaLeida(maquina) {
    maquinaOrigen = 'rfid';
    _maquinaLeida = { id: maquina.id, operario: operarioActual };
}


/**
 * Paso común al elegir máquina: la inspección, la gaveta de la herramienta si la
 * tiene (solo la luz) y la lectura, que se pide una sola vez, haya PTL o no.
 * Devuelve false si no se puede usar o el operario prefiere elegir otra.
 * 'yaLeida' es que la han elegido pasándola por el lector.
 */
async function identificarMaquina(maquina, yaLeida) {
    maquinaOrigen = 'pantalla';
    const situacion = await _comprobarInspeccion(maquina, yaLeida);
    if (!situacion) return false;
    if (situacion === 'sustituta') {
        // La sustituta no tiene etiqueta: confirmada en pantalla. La gaveta,
        // si la hay, solo da la luz (nada de pedir la etiqueta de la original).
        await verificarMaquinaPtl(maquina, true);
        maquinaOrigen = 'sustituta';
        return true;
    }

    const pideLectura = (maquina.tipo_operacion || 'MANUAL') === 'MANUAL' && !!maquina.tag_uid;
    const yaPasada = yaLeida || !!(_maquinaLeida && _maquinaLeida.id === maquina.id
                                   && _maquinaLeida.operario === operarioActual);

    // El punto de partida se toma antes de la gaveta: si la pasa nada más cogerla,
    // esa lectura tiene que contar.
    let inicio = null;
    if (pideLectura && !yaPasada && puestoSeleccionado && puestoSeleccionado.id) {
        try { inicio = await _consultarMaquinaLeida(); } catch (e) { /* sin servidor se sigue */ }
    }

    const confirmadaPorGaveta = await verificarMaquinaPtl(maquina, pideLectura);
    if (yaLeida || confirmadaPorGaveta) {
        _apuntarMaquinaLeida(maquina);
        return true;
    }
    if (!pideLectura) return true;
    if (yaPasada) {
        maquinaOrigen = 'rfid';
        return true;
    }
    if (!inicio || !inicio.activo) return true;

    return await _esperarLecturaMaquina(maquina, inicio.ahora);
}


/**
 * Avisa si la inspección caduca pronto, cada vez que se usa la máquina, y no deja
 * seguir si ha caducado. Desde el aviso se puede marcar como enviada a
 * calibración y registrar la sustituta (app/calibracion.py). Pregunta al
 * servidor para ver la fecha de ahora. Sin respuesta se sigue: el bloqueo de
 * verdad está en datos_trabajo_v3.
 *
 * Devuelve true (seguir como siempre), false (elegir otra) o 'sustituta'
 * (seguir con la sustituta, confirmada en pantalla). 'yaLeida': la original
 * acaba de pasar por el lector, así que, si estaba en calibración, ha vuelto.
 */
async function _comprobarInspeccion(maquina, yaLeida) {
    let d = await _situacionMaquina(maquina);
    if (!d) return true;
    let devolucionOfrecida = false;
    for (;;) {
        if (!d.calibracion) {
            if (d.estado !== 'aviso' && !d.bloquea) return true;
            const accion = await _panelInspeccion(maquina, d);
            if (accion !== 'calibracion') return !d.bloquea;
            const enviada = await _enviarCalibracion(maquina);
            if (!enviada) continue;
            d = enviada;
            const conSustituta = await _formSustituta(maquina);
            if (conSustituta) d = conSustituta;
            continue;
        }

        let accion;
        if (yaLeida && !devolucionOfrecida) {
            devolucionOfrecida = true;
            accion = 'devuelta';
        } else {
            accion = await _panelCalibracion(maquina, d);
        }
        if (accion === 'si') return 'sustituta';
        if (accion === 'otra') return false;
        if (accion === 'sustituta') {
            d = (await _formSustituta(maquina)) || d;
        } else if (accion === 'devuelta') {
            const devuelta = await _panelDevolucion(maquina, yaLeida);
            if (devuelta) {
                if (devuelta.via === 'rfid') _apuntarMaquinaLeida(maquina);
                d = devuelta.situacion;
            }
        }
    }
}


async function _situacionMaquina(maquina) {
    try {
        const r = await fetch(`/api/maquinas/${encodeURIComponent(maquina.id)}/inspeccion`);
        const d = await r.json();
        return d && d.success ? d : null;
    } catch (e) { return null; }
}


async function _postCalibracion(maquina, accion, cuerpo) {
    try {
        const r = await fetch(`/api/maquinas/${encodeURIComponent(maquina.id)}/calibracion/${accion}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                operario: operarioActual || '',
                puesto_id: (puestoSeleccionado && puestoSeleccionado.id) || '',
                ...(cuerpo || {})
            })
        });
        return await r.json();
    } catch (e) {
        return { success: false, motivo: 'No hay conexión con el servidor', consejo: 'Vuelve a intentarlo' };
    }
}


// ── Ventanas de calibración. Todas con el mismo aspecto que el resto de esta
// pantalla; los textos que vienen del servidor van con textContent.

const _CAL_BTN = 'border-radius:8px; padding:10px 18px; cursor:pointer; font-size:0.95em; margin:4px;';
const _CAL_BTN_PRIMARIO = `background:#0d6efd; color:#fff; border:none; ${_CAL_BTN}`;
const _CAL_BTN_SECUNDARIO = `background:#fff; color:#495057; border:1px solid #adb5bd; ${_CAL_BTN}`;
const _CAL_BTN_AVISO = `background:#b45309; color:#fff; border:none; ${_CAL_BTN}`;
const _CAL_CAMPO = 'font-size:1.2em; padding:8px 10px; border:1px solid #adb5bd; border-radius:8px;';

function _overlayCalibracion(html) {
    const overlay = document.createElement('div');
    overlay.id = 'maquina-inspeccion-overlay';
    overlay.style.cssText = `
        position: fixed; inset: 0; z-index: 10000;
        background: rgba(0,0,0,0.75);
        display: flex; align-items: center; justify-content: center;
    `;
    overlay.innerHTML = `
        <div style="background:#fff; border-radius:14px; padding:32px 40px; max-width:560px;
                    text-align:center; box-shadow:0 10px 40px rgba(0,0,0,0.35);">
            ${html}
            <div class="cal-aviso" style="display:none; background:#f8d7da; color:#842029;
                 border:1px solid #f5c2c7; border-radius:8px; padding:10px; margin:12px 0;
                 font-weight:bold;"></div>
        </div>
    `;
    document.body.appendChild(overlay);
    return overlay;
}

function _avisoCalibracion(overlay, d) {
    const aviso = overlay.querySelector('.cal-aviso');
    aviso.textContent = [d.motivo || d.message || 'No se ha podido guardar', d.consejo].filter(Boolean).join('. ');
    aviso.style.display = 'block';
}

function _textos(overlay, d) {
    const motivo = overlay.querySelector('.inspeccion-motivo');
    const consejo = overlay.querySelector('.inspeccion-consejo');
    if (motivo) motivo.textContent = d.motivo || '';
    if (consejo) consejo.textContent = d.consejo || '';
}

/** Espera a que se pulse un botón con data-accion; resuelve con su valor. */
function _esperarAccion(overlay) {
    return new Promise(resolve => {
        overlay.querySelectorAll('[data-accion]').forEach(b => {
            b.onclick = () => { overlay.remove(); resolve(b.dataset.accion); };
        });
    });
}


/** Aviso de inspección. Resuelve 'ok', 'otra' o 'calibracion'. */
function _panelInspeccion(maquina, d) {
    const overlay = _overlayCalibracion(`
        <div style="font-size:3em; line-height:1;">${d.bloquea ? '⛔' : '⚠️'}</div>
        <h2 style="margin:12px 0 4px; color:${d.bloquea ? '#dc3545' : '#b45309'};">
            ${d.bloquea ? 'No se puede usar esta máquina' : 'Inspección a punto de caducar'}
        </h2>
        <div style="font-size:1.4em; font-weight:bold; color:#212529; margin:10px 0;">
            🔧 ${_textoMaquina(maquina)}
        </div>
        <div class="inspeccion-motivo" style="font-weight:600; color:#212529; margin-bottom:8px;"></div>
        <div class="inspeccion-consejo" style="color:#6c757d; margin-bottom:18px;"></div>
        <button id="maquina-inspeccion-calibracion" type="button" data-accion="calibracion"
                style="${_CAL_BTN_AVISO}">🧪 Enviada a calibración</button>
        <button id="maquina-inspeccion-ok" type="button" data-accion="${d.bloquea ? 'otra' : 'ok'}"
                style="${_CAL_BTN_PRIMARIO}">
            ${d.bloquea ? 'Elegir otra máquina' : 'Entendido'}
        </button>
    `);
    _textos(overlay, d);
    return _esperarAccion(overlay);
}


/** Marca la máquina como enviada. Devuelve la situación nueva, o null. */
async function _enviarCalibracion(maquina) {
    const d = await _postCalibracion(maquina, 'enviar');
    if (d && d.success) return d;
    const overlay = _overlayCalibracion(`
        <h2 style="margin:0 0 12px; color:#dc3545;">No se ha podido marcar</h2>
        <button type="button" data-accion="ok" style="${_CAL_BTN_PRIMARIO}">Volver</button>
    `);
    _avisoCalibracion(overlay, d || {});
    await _esperarAccion(overlay);
    return null;
}


/** Datos de la sustituta. Devuelve la situación nueva, o null si no hay sustituta. */
function _formSustituta(maquina) {
    const overlay = _overlayCalibracion(`
        <div style="font-size:3em; line-height:1;">🔁</div>
        <h2 style="margin:12px 0 4px; color:#0d6efd;">Herramienta sustituta</h2>
        <div style="color:#6c757d; margin-bottom:16px;">
            Mientras ${_textoMaquina(maquina)} está en calibración se engasta con la sustituta.
            Escribe su número y hasta cuándo vale su calibración.
        </div>
        <div style="display:flex; align-items:center; justify-content:center; gap:6px; margin-bottom:12px;">
            <span style="font-size:1.2em; font-weight:bold; color:#212529;">mrkTENCRIM</span>
            <input id="cal-numero" type="text" inputmode="numeric" pattern="[0-9]*" maxlength="12"
                   placeholder="número" autocomplete="off" style="${_CAL_CAMPO} width:9em;">
        </div>
        <label style="display:block; color:#495057; margin-bottom:16px;">
            Calibración válida hasta (mes de la etiqueta)<br>
            <input id="cal-mes" type="month" style="${_CAL_CAMPO} margin-top:6px;">
        </label>
        <button id="cal-sin" type="button" style="${_CAL_BTN_SECUNDARIO}">No hay sustituta</button>
        <button id="cal-guardar" type="button" style="${_CAL_BTN_PRIMARIO}">Guardar sustituta</button>
    `);
    const numero = overlay.querySelector('#cal-numero');
    numero.addEventListener('input', () => { numero.value = numero.value.replace(/\D/g, ''); });
    setTimeout(() => numero.focus(), 50);
    return new Promise(resolve => {
        overlay.querySelector('#cal-sin').onclick = () => { overlay.remove(); resolve(null); };
        const guardar = overlay.querySelector('#cal-guardar');
        guardar.onclick = async () => {
            guardar.disabled = true;
            const d = await _postCalibracion(maquina, 'sustituta', {
                numero: numero.value, valida_hasta: overlay.querySelector('#cal-mes').value });
            guardar.disabled = false;
            if (d && d.success) { overlay.remove(); resolve(d); return; }
            _avisoCalibracion(overlay, d || {});
        };
    });
}


/**
 * La máquina está en calibración. Con sustituta, pide confirmar que se usa esa;
 * sin ella (o caducada) no deja seguir. Resuelve 'si', 'otra', 'sustituta'
 * (registrar otra) o 'devuelta' (ha vuelto la original).
 */
function _panelCalibracion(maquina, d) {
    const sust = d.calibracion.sustituta;
    const puedeSeguir = sust && !d.bloquea;
    const titulo = !sust ? 'En calibración, sin sustituta'
                 : (d.bloquea ? 'Sustituta caducada' : '¿Estás usando la sustituta?');
    const overlay = _overlayCalibracion(`
        <div style="font-size:3em; line-height:1;">${puedeSeguir ? '🔁' : '⛔'}</div>
        <h2 style="margin:12px 0 4px; color:${puedeSeguir ? '#0d6efd' : '#dc3545'};">${titulo}</h2>
        <div style="color:#6c757d; margin-top:6px;">🔧 ${_textoMaquina(maquina)} está en calibración</div>
        ${sust ? `<div style="font-size:1.8em; font-weight:bold; color:#212529; margin:10px 0;">
                      ${sust.matricula}</div>` : ''}
        <div class="inspeccion-motivo" style="font-weight:600; color:#b45309; margin-bottom:8px;"></div>
        <div class="inspeccion-consejo" style="color:#6c757d; margin-bottom:18px;"></div>
        ${puedeSeguir ? `<div style="color:#495057; margin-bottom:14px;">
            La sustituta no tiene etiqueta: confirma que es la herramienta que tienes en la mano.</div>` : ''}
        <div>
            ${puedeSeguir ? `<button type="button" data-accion="si" style="${_CAL_BTN_PRIMARIO}">
                ✅ Sí, es esta</button>` : ''}
            <button type="button" data-accion="sustituta" style="${puedeSeguir ? _CAL_BTN_SECUNDARIO : _CAL_BTN_PRIMARIO}">
                ${sust ? 'Registrar otra sustituta' : 'Registrar sustituta'}</button>
        </div>
        <div>
            <button type="button" data-accion="devuelta" style="${_CAL_BTN_AVISO}">
                ↩️ Herramienta original devuelta</button>
            <button type="button" data-accion="otra" style="${_CAL_BTN_SECUNDARIO}">Elegir otra máquina</button>
        </div>
    `);
    // Una sustituta vigente no necesita explicación; el resto lleva su motivo.
    if (!(sust && d.estado === 'sustituta')) _textos(overlay, d);
    return _esperarAccion(overlay);
}


/**
 * Ha vuelto la original. Primero el mes nuevo de inspección; después pasarla
 * por el lector de ESTE puesto. Solo si ese no contesta se elige otro, y desde
 * ese momento hay unos segundos para pasarla: así no cuenta una lectura de otro
 * operario en otro puesto. Sin ningún lector (o máquina sin etiqueta) lo
 * confirma un supervisor. 'yaLeida': acaba de pasar por el lector del puesto.
 * Devuelve {situacion, via} o null si se cancela.
 */
function _panelDevolucion(maquina, yaLeida) {
    const id = encodeURIComponent(maquina.id);
    const puestoId = (puestoSeleccionado && puestoSeleccionado.id) || '';
    const overlay = _overlayCalibracion(`
        <div style="font-size:3em; line-height:1;">↩️</div>
        <h2 style="margin:12px 0 4px; color:#0d6efd;">Vuelve la herramienta original</h2>
        <div style="font-size:1.4em; font-weight:bold; color:#212529; margin:10px 0;">
            🔧 ${_textoMaquina(maquina)}
        </div>
        <div id="cal-zona" style="margin-bottom:14px;"></div>
        <button type="button" id="cal-cancelar" style="${_CAL_BTN_SECUNDARIO}">Cancelar</button>
    `);
    const zona = overlay.querySelector('#cal-zona');
    const aviso = overlay.querySelector('.cal-aviso');
    let mes = '';
    let temporizador = null;
    let parar = () => { if (temporizador) { clearInterval(temporizador); temporizador = null; } };

    return new Promise(resolve => {
        const acabar = valor => { parar(); overlay.remove(); resolve(valor); };
        overlay.querySelector('#cal-cancelar').onclick = () => acabar(null);
        const limpiarAviso = () => { aviso.style.display = 'none'; };
        const boton = (texto, estilo, alPulsar) => {
            const b = document.createElement('button');
            b.type = 'button';
            b.style.cssText = estilo;
            b.textContent = texto;
            b.onclick = alPulsar;
            return b;
        };
        const texto = (t, estilo) => {
            const div = document.createElement('div');
            div.style.cssText = estilo || 'color:#495057; margin-bottom:10px;';
            div.textContent = t;
            return div;
        };
        const botonSupervisor = () => boton('Que lo confirme un supervisor', _CAL_BTN_SECUNDARIO, pasoSupervisor);

        const devolver = async cuerpo => {
            const d = await _postCalibracion(maquina, 'devolver', { inspeccion: mes, ...cuerpo });
            if (d && d.success) {
                acabar({ situacion: d, via: cuerpo.usuario ? 'supervisor' : 'rfid' });
                return true;
            }
            _avisoCalibracion(overlay, d || {});
            return false;
        };

        // 1. El mes nuevo, antes de nada: así la lectura se usa en cuanto llega.
        const pasoMes = () => {
            zona.innerHTML = `
                <label style="display:block; color:#495057; margin-bottom:12px;">
                    Mes nuevo de inspección (el de la etiqueta)<br>
                    <input id="cal-mes-nuevo" type="month" style="${_CAL_CAMPO} margin-top:6px;">
                </label>`;
            zona.appendChild(boton('Continuar', _CAL_BTN_PRIMARIO, async () => {
                mes = zona.querySelector('#cal-mes-nuevo').value;
                if (!mes) {
                    _avisoCalibracion(overlay, { motivo: 'Falta el mes nuevo de inspección',
                                                 consejo: 'Elige el mes que marca la etiqueta' });
                    return;
                }
                limpiarAviso();
                // Recién pasada por el lector del puesto: se intenta con esa lectura.
                if (yaLeida && puestoId && await devolver({ lector: puestoId })) return;
                if (!maquina.tag_uid) pasoSupervisor();
                else pasoLectores();
            }));
        };

        // 2. ¿Qué lector? El del puesto si contesta; si no, elegir otro.
        const pasoLectores = async () => {
            parar();
            limpiarAviso();
            zona.innerHTML = '';
            zona.appendChild(texto('Buscando lectores…'));
            let l = null;
            try {
                l = await (await fetch(`/api/maquinas/calibracion/lectores?puesto_id=${encodeURIComponent(puestoId)}`)).json();
            } catch (e) { /* sin respuesta: queda el supervisor */ }
            zona.innerHTML = '';
            if (l && l.propio) {
                esperar(l.propio, 'el lector de este puesto', false);
                return;
            }
            const otros = (l && l.otros) || [];
            if (!otros.length) {
                zona.appendChild(texto('No hay ningún lector disponible ahora mismo.',
                                       'color:#842029; font-weight:600; margin-bottom:10px;'));
                zona.appendChild(botonSupervisor());
                return;
            }
            zona.appendChild(texto('El lector de este puesto no responde. Elige por qué lector la vas a pasar:',
                                   'color:#842029; font-weight:600; margin-bottom:10px;'));
            otros.forEach(o => zona.appendChild(
                boton(`📡 ${o.nombre}`, _CAL_BTN_PRIMARIO, () => esperar(o.puesto_id, `el lector de ${o.nombre}`, true))));
            zona.appendChild(document.createElement('br'));
            zona.appendChild(botonSupervisor());
        };

        // 3. Unos segundos para pasarla por el lector elegido.
        const esperar = async (lector, nombre, otro) => {
            parar();
            limpiarAviso();
            zona.innerHTML = '';
            let since = null;
            let segundos = 30;
            try {
                const l = await (await fetch(`/api/maquinas/calibracion/lectores?puesto_id=${encodeURIComponent(puestoId)}`)).json();
                since = l.ahora;
                segundos = l.segundos || segundos;
            } catch (e) { /* sin hora del servidor no se puede comprobar */ }
            if (!since) {
                _avisoCalibracion(overlay, { motivo: 'No hay conexión con el servidor', consejo: 'Vuelve a intentarlo' });
                zona.appendChild(boton('Volver a intentar', _CAL_BTN_PRIMARIO, () => esperar(lector, nombre, otro)));
                return;
            }
            const cuenta = texto('', 'font-size:2.4em; font-weight:bold; color:#0d6efd; margin:6px 0;');
            zona.appendChild(texto(`📡 Pasa la herramienta original por ${nombre}.`,
                                   'color:#212529; font-weight:600; margin-bottom:6px;'));
            zona.appendChild(cuenta);
            zona.appendChild(botonSupervisor());

            const limite = Date.now() + segundos * 1000;
            let ocupado = false;
            const pintar = () => { cuenta.textContent = `${Math.max(0, Math.ceil((limite - Date.now()) / 1000))} s`; };
            pintar();
            temporizador = setInterval(async () => {
                pintar();
                if (Date.now() > limite) {
                    parar();
                    zona.innerHTML = '';
                    zona.appendChild(texto(`No se ha leído a tiempo en ${nombre}.`,
                                           'color:#842029; font-weight:600; margin-bottom:10px;'));
                    zona.appendChild(boton('Volver a intentar', _CAL_BTN_PRIMARIO, () => esperar(lector, nombre, otro)));
                    if (otro) zona.appendChild(boton('Elegir otro lector', _CAL_BTN_SECUNDARIO, pasoLectores));
                    zona.appendChild(botonSupervisor());
                    return;
                }
                if (ocupado) return;
                ocupado = true;
                try {
                    const d = await (await fetch(`/api/maquinas/${id}/calibracion/lectura?lector=${
                        encodeURIComponent(lector)}&since=${encodeURIComponent(since)}`)).json();
                    if (temporizador && d && d.leida) {
                        parar();
                        zona.innerHTML = '';
                        zona.appendChild(texto('✅ Herramienta original comprobada',
                                               'color:#0f5132; font-weight:bold; margin-bottom:10px;'));
                        if (!await devolver({ lector, since })) {
                            zona.appendChild(boton('Volver a intentar', _CAL_BTN_PRIMARIO, pasoLectores));
                        }
                    }
                } catch (e) { /* un sondeo perdido no rompe nada */ }
                ocupado = false;
            }, MAQUINA_SONDEO_MS);
        };

        // Sin lector que valga: el supervisor, con su usuario y clave.
        const pasoSupervisor = async () => {
            parar();
            limpiarAviso();
            zona.innerHTML = `
                <div style="color:#495057; margin-bottom:10px;">
                    ${maquina.tag_uid ? 'Sin lector, la devolución la confirma un supervisor.'
                                      : 'Esta máquina no tiene etiqueta: la devolución la confirma un supervisor.'}
                </div>
                <select id="cal-sup-usuario" style="${_CAL_CAMPO} margin:4px;"><option value="">Supervisor…</option></select>
                <input id="cal-sup-clave" type="password" placeholder="Clave" autocomplete="off"
                       style="${_CAL_CAMPO} margin:4px; width:9em;"><br>`;
            const confirmar = boton('Confirmar devolución', _CAL_BTN_PRIMARIO, async () => {
                const usuario = zona.querySelector('#cal-sup-usuario').value;
                if (!usuario) {
                    _avisoCalibracion(overlay, { motivo: 'Elige el supervisor', consejo: 'Y que ponga su clave' });
                    return;
                }
                confirmar.disabled = true;
                await devolver({ usuario, clave: zona.querySelector('#cal-sup-clave').value });
                confirmar.disabled = false;
            });
            zona.appendChild(confirmar);
            if (maquina.tag_uid) zona.appendChild(boton('Volver al lector', _CAL_BTN_SECUNDARIO, pasoLectores));
            try {
                const s = await (await fetch('/api/ensayos/supervisores')).json();
                const select = zona.querySelector('#cal-sup-usuario');
                (s.supervisores || []).forEach(sup => {
                    const op = document.createElement('option');
                    op.value = sup.id;
                    op.textContent = sup.nombre;
                    select.appendChild(op);
                });
            } catch (e) { /* sin lista no se puede elegir: el aviso lo dirá al confirmar */ }
        };

        pasoMes();
    });
}


/** Panel «pasa la máquina por el lector». Resuelve a false si se elige otra. */
function _esperarLecturaMaquina(maquina, desde) {
    const overlay = document.createElement('div');
    overlay.id = 'maquina-rfid-overlay';
    overlay.style.cssText = `
        position: fixed; inset: 0; z-index: 10000;
        background: rgba(0,0,0,0.75);
        display: flex; align-items: center; justify-content: center;
    `;
    overlay.innerHTML = `
        <div style="background:#fff; border-radius:14px; padding:32px 40px; max-width:520px;
                    text-align:center; box-shadow:0 10px 40px rgba(0,0,0,0.35);">
            <div style="font-size:3em; line-height:1;">📡</div>
            <h2 style="margin:12px 0 4px; color:#0d6efd;">Pasa la máquina por el lector</h2>
            <div style="font-size:1.8em; font-weight:bold; color:#212529; margin:10px 0;">
                🔧 ${_textoMaquina(maquina)}
            </div>
            <div style="color:#6c757d; margin-bottom:18px;">
                Acerca su etiqueta al lector del puesto para que el report diga qué máquina
                has usado. Si la etiqueta no responde, puedes continuar sin confirmar.
            </div>
            <div id="maquina-rfid-aviso" style="display:none; background:#f8d7da; color:#842029;
                 border:1px solid #f5c2c7; border-radius:8px; padding:10px; margin-bottom:16px;
                 font-weight:bold;"></div>
            <button id="maquina-rfid-otra" type="button"
                    style="background:#fff; color:#495057; border:1px solid #adb5bd; border-radius:8px;
                           padding:10px 18px; cursor:pointer; font-size:0.95em; margin-right:8px;">
                Elegir otra máquina
            </button>
            <button id="maquina-rfid-saltar" type="button"
                    style="background:#6c757d; color:#fff; border:none; border-radius:8px;
                           padding:10px 18px; cursor:pointer; font-size:0.95em;">
                Continuar sin confirmar
            </button>
        </div>
    `;
    document.body.appendChild(overlay);

    return new Promise(resolve => {
        let since = desde;
        let terminado = false;
        const acabar = valor => {
            if (terminado) return;
            terminado = true;
            clearInterval(temporizador);
            overlay.remove();
            resolve(valor);
        };
        overlay.querySelector('#maquina-rfid-otra').onclick = () => acabar(false);
        overlay.querySelector('#maquina-rfid-saltar').onclick = () => {
            maquinaOrigen = 'sin_confirmar';
            acabar(true);
        };
        const temporizador = setInterval(async () => {
            try {
                const d = await _consultarMaquinaLeida(since);
                if (terminado || !d || !d.lectura) return;
                since = d.lectura.ts;
                if (d.lectura.maquina.id === maquina.id) {
                    _apuntarMaquinaLeida(maquina);
                    acabar(true);
                    return;
                }
                // La ha pasado el operario de la otra ventana de este PC para
                // la suya: no es un error de este, no se le avisa.
                if (await VentanasV3.maquinaEnOtra(d.lectura.maquina.id)) return;
                if (terminado) return;
                const aviso = overlay.querySelector('#maquina-rfid-aviso');
                aviso.textContent = `⚠️ Esa herramienta es ${_textoMaquina(d.lectura.maquina)}. `
                                  + `Pasa ${_textoMaquina(maquina)} o elige otra máquina.`;
                aviso.style.display = 'block';
            } catch (e) { /* un sondeo perdido no rompe nada */ }
        }, MAQUINA_SONDEO_MS);
    });
}


function pararEscuchaMaquina() {
    _escuchaMaquinaId++;
    if (_escuchaMaquinaTimer) {
        clearInterval(_escuchaMaquinaTimer);
        _escuchaMaquinaTimer = null;
    }
}


function _pintarAvisoEscucha(texto, esError) {
    const lista = document.getElementById('modal-maquina-lista-contenido');
    if (!lista) return;
    let aviso = document.getElementById('modal-maquina-aviso-rfid');
    if (!aviso) {
        aviso = document.createElement('div');
        aviso.id = 'modal-maquina-aviso-rfid';
        aviso.style.cssText = 'border-radius:8px; padding:10px 14px; margin-bottom:12px; font-weight:600;';
        lista.parentNode.insertBefore(aviso, lista);
    }
    aviso.style.display = texto ? '' : 'none';
    aviso.style.background = esError ? '#f8d7da' : '#cfe2ff';
    aviso.style.color = esError ? '#842029' : '#084298';
    aviso.textContent = texto || '';
}


/**
 * Mientras se ve la lista de máquinas, pasar una por el lector la elige.
 * 'terminalesBono' son los terminales del bono (vacío = no se ha podido saber).
 */
async function iniciarEscuchaMaquina(terminalesBono) {
    pararEscuchaMaquina();
    const esta = _escuchaMaquinaId;
    _pintarAvisoEscucha('');
    if (!puestoSeleccionado || !puestoSeleccionado.id) return;

    let inicio = null;
    try { inicio = await _consultarMaquinaLeida(); } catch (e) { return; }
    if (esta !== _escuchaMaquinaId || !inicio || !inicio.activo) return;
    if (document.getElementById('modal-maquina').classList.contains('hidden')) return;

    _pintarAvisoEscucha('📡 Pasa la máquina por el lector, o elígela en la lista.');
    let since = inicio.ahora;
    _escuchaMaquinaTimer = setInterval(async () => {
        // Se ha salido de la lista por cualquier otro camino (volver, cambiar de bono...)
        if (document.getElementById('modal-maquina').classList.contains('hidden')) {
            pararEscuchaMaquina();
            return;
        }
        try {
            const d = await _consultarMaquinaLeida(since);
            if (!_escuchaMaquinaTimer || !d || !d.lectura) return;
            since = d.lectura.ts;
            const maquina = d.lectura.maquina;
            // El lector es del puesto, no de la ventana: una máquina que ya
            // tiene (o está esperando) la otra ventana de este PC es para ella.
            if (await VentanasV3.maquinaEnOtra(maquina.id)) return;
            if (esta !== _escuchaMaquinaId) return;
            const asignados = maquina.terminales_asignados || [];
            const conTrabajo = terminalesBono.length > 0
                ? asignados.some(t => terminalesBono.includes(t))
                : asignados.length > 0;
            if (!conTrabajo) {
                _pintarAvisoEscucha(`${_textoMaquina(maquina)} no tiene terminales en este bono. Pasa otra o elígela en la lista.`, true);
                return;
            }
            await continuarConMaquina(maquina, true);
        } catch (e) { /* un sondeo perdido no rompe nada */ }
    }, MAQUINA_SONDEO_MS);
}
