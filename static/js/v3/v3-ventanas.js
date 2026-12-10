// v3-ventanas.js — Dos operarios en el mismo PC, cada uno en su ventana.
//
// En planta se ha visto (y se quiere poder hacer) un PC de puesto con dos
// ventanas de engastado lado a lado: un operario en cada mitad de la pantalla,
// cada uno con su máquina, a veces en el mismo bono. El servidor ya lo aguanta
// como si fueran dos PCs (bloqueo de paquetes por sesión de máquina, progreso
// por terminal bajo candado, pantalla del carro por operario). Lo que es del
// NAVEGADOR y no de la ventana es lo que hay que repartir aquí:
//
//   - La sesión de Flask (el operario que adoptó el gate de tarjeta) es una
//     sola para todas las ventanas. Sin esto, la segunda ventana entraba sola
//     como el operario de la primera, y el report le apuntaba a él el trabajo
//     de los dos. Ahora la segunda pide la tarjeta de su operario.
//   - El lector del puesto también es uno: una etiqueta de máquina leída no
//     dice para qué ventana es. La que ya tiene esa máquina (o la espera) se
//     la queda; la otra la ignora.
//   - La misma máquina no puede estar en las dos (la segunda le quitaría a la
//     primera su sesión de bloqueo de paquetes).
//   - El pick-to-light es una orden por puesto: lo usa una ventana a la vez.
//     La otra trabaja sin luz ese terminal, como en un puesto sin gavetas.
//
// Las ventanas se hablan con BroadcastChannel (mismo navegador, mismo origen;
// funciona también por http en la red de planta, al revés que navigator.locks).
// Sin BroadcastChannel todo responde "no hay otra ventana": el comportamiento
// de siempre. Dos navegadores distintos (Chrome y Edge) no comparten nada, ni
// sesión ni canal: ahí cada uno ya pide su tarjeta, y lo único compartido es
// el lector, que el servidor resuelve igual que entre dos PCs.
//
// Empates: lo que una ventana ya ha dado por suyo no se lo quita otra. Si dos
// lo reclaman a la vez (las dos en la lista de máquinas cuando pasa una
// etiqueta), gana la que lo reclamó antes y, a igual hora, la de id menor. Así
// exactamente una de las dos cede.

const VentanasV3 = (function () {
    'use strict';

    const ID = Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
    // Lo máximo que se espera a que contesten las demás. Contestan en
    // milisegundos y en cuanto lo han hecho todas se sigue; el máximo solo se
    // agota si una ventana conocida se colgó sin despedirse (y entonces se
    // olvida). Es generoso a propósito: quedarse corto es creer que no hay
    // otra ventana cuando sí la hay, que es justo el fallo que esto evita.
    const ESPERA_MS = 1000;

    const canal = (typeof BroadcastChannel === 'function')
        ? new BroadcastChannel('engastado-v3-ventanas') : null;

    const conocidas = new Set();      // ids de otras ventanas vivas
    const preguntas = new Map();      // id de pregunta -> {respuestas, resolver, faltan}

    let login = null;                 // {id, desde} del login de ESTA ventana
    let maquina = null;               // {id, desde, comprobando} de la máquina de ESTA ventana
    let ptl = null;                   // {puesto_id, desde, comprobando}
    let loginSesionAjeno = null;      // login de la sesión del navegador que es de otra ventana

    // Las globales de V3 son 'let' de otros ficheros (no cuelgan de window):
    // se leen por su nombre, y si el fichero no está cargado, undefined.
    function _leer(f) {
        try { return f(); } catch (e) { return undefined; }
    }
    const _operario = () => _leer(() => operarioActual);
    const _loginPropio = () => _leer(() => operarioLoginId);
    const _maquinaSel = () => _leer(() => maquinaSeleccionada);

    function _puestoId() {
        const p = _leer(() => puestoSeleccionado);
        return (p && p.id) || null;
    }

    // El login reclamado es de esta ventana aunque todavía no esté en
    // operarioLoginId (la entrada por tarjeta lo fija unos instantes después).
    // Si operarioLoginId pasa a ser otro (el latido se re-identificó), manda
    // ese, que lleva tiempo siendo suyo.
    function _loginActual() {
        const propio = _loginPropio();
        if (login && (!propio || login.comprobando || login.id === propio)) return login;
        return propio ? { id: propio, desde: 0 } : null;
    }

    // La máquina es de la ventana desde que la reclama (al elegirla, antes
    // incluso de pasarla por el lector) hasta que vuelve a abrir la lista de
    // máquinas (abrirModalMaquina la suelta): mientras espera su etiqueta, la
    // lectura tiene que ser suya y no de la otra ventana.
    function _maquinaActual() {
        return maquina;
    }

    function _ptlActual() {
        // 'reservado': entre que se decide encender y que llega la respuesta
        // del servidor todavía no hay gavetaLuzActual, pero la luz ya es suya.
        if (ptl && (ptl.comprobando || ptl.reservado)) return ptl;
        const hay = _leer(() => _hayPtlPendiente);
        if (typeof hay === 'function' && hay()) {
            return { puesto_id: _puestoId(), desde: (ptl && ptl.desde) || 0 };
        }
        return null;
    }

    function estado() {
        const l = _loginActual();
        const m = _maquinaActual();
        const p = _ptlActual();
        return {
            ventana: ID,
            operario: _operario() || null,
            puesto_id: _puestoId(),
            login_id: l ? l.id : null,
            login_desde: l ? l.desde : 0,
            login_firme: !!(l && !l.comprobando),
            maquina_id: m ? m.id : null,
            maquina_desde: m ? m.desde : 0,
            maquina_firme: !!(m && !m.comprobando),
            maquina_nombre: (_maquinaSel() || {}).nombre || null,
            ptl_puesto_id: p ? p.puesto_id : null,
            ptl_desde: p ? p.desde : 0,
            ptl_firme: !!(p && !p.comprobando),
        };
    }

    if (canal) {
        canal.onmessage = function (e) {
            const m = e.data || {};
            if (!m.de || m.de === ID) return;
            if (m.tipo === 'adios') { conocidas.delete(m.de); return; }
            conocidas.add(m.de);
            if (m.tipo === 'hola') {
                canal.postMessage({ tipo: 'aqui', de: ID });
            } else if (m.tipo === 'pregunta') {
                canal.postMessage({ tipo: 'respuesta', de: ID, para: m.de, q: m.q, estado: estado() });
            } else if (m.tipo === 'respuesta' && m.para === ID) {
                const p = preguntas.get(m.q);
                if (!p) return;
                p.respuestas.push(m.estado);
                p.faltan.delete(m.de);
                if (p.faltan.size === 0) p.resolver();
            }
        };
        canal.postMessage({ tipo: 'hola', de: ID });
        window.addEventListener('pagehide', function () {
            try { canal.postMessage({ tipo: 'adios', de: ID }); } catch (e) { /* cerrando */ }
        });
    }

    // Recién abierta, la ventana aún no sabe de las demás: se entera cuando
    // contestan a su 'hola' (milisegundos). Hasta entonces, "no hay ninguna"
    // podría ser solo que no han contestado todavía.
    const ARRANQUE_MS = 400;
    const arranque = Date.now();

    /** Estado de las demás ventanas de engastado de este navegador. */
    async function otras() {
        if (!canal) return [];
        const falta = ARRANQUE_MS - (Date.now() - arranque);
        if (conocidas.size === 0 && falta > 0) {
            await new Promise(function (r) { setTimeout(r, falta); });
        }
        if (conocidas.size === 0) return [];
        const q = ID + ':' + Math.random().toString(36).slice(2);
        return new Promise(function (resolve) {
            const p = { respuestas: [], faltan: new Set(conocidas), resolver: null };
            let hecho = false;
            p.resolver = function () {
                if (hecho) return;
                hecho = true;
                preguntas.delete(q);
                // La que no contesta se ha cerrado sin despedirse (cuelgue):
                // se olvida para no esperarla la próxima vez.
                p.faltan.forEach(function (id) { conocidas.delete(id); });
                resolve(p.respuestas);
            };
            preguntas.set(q, p);
            canal.postMessage({ tipo: 'pregunta', de: ID, q: q });
            setTimeout(p.resolver, ESPERA_MS);
        });
    }

    // ¿Gana 'otra' a mi reclamo hecho en 'desde'? Lo que la otra ya ha dado
    // por suyo gana siempre. Si las dos están comprobando a la vez, la más
    // antigua y, en el mismo milisegundo, la de id menor: la comparación es la
    // misma vista desde las dos, así que exactamente una cede.
    function _ganaOtra(firmeOtra, desdeOtra, idOtra, desdeMia) {
        if (firmeOtra) return true;
        return desdeOtra < desdeMia || (desdeOtra === desdeMia && idOtra < ID);
    }

    /**
     * Esta ventana quiere trabajar con ese login. Devuelve null si es suyo, o
     * el estado de la ventana que ya lo tiene (y entonces no se queda con él).
     */
    async function reclamarLogin(loginId) {
        if (!loginId) return null;
        const previo = login;
        const mio = { id: loginId, desde: Date.now(), comprobando: true };
        login = mio;
        const rival = (await otras()).find(function (o) {
            return o.login_id === loginId && _ganaOtra(o.login_firme, o.login_desde, o.ventana, mio.desde);
        }) || null;
        if (login === mio) login = rival ? previo : { id: loginId, desde: mio.desde };
        return rival;
    }

    /** Ventana que tiene (o está cogiendo) esa máquina, o null. */
    async function maquinaEnOtra(maquinaId) {
        if (!maquinaId) return null;
        return (await otras()).find(function (o) { return o.maquina_id === maquinaId; }) || null;
    }

    /**
     * Esta ventana elige esa máquina. null = es suya; si no, el estado de la
     * ventana que la tiene (y esta no se la queda).
     */
    async function reclamarMaquina(maquinaId) {
        if (!maquinaId) return null;
        const previo = maquina;
        const mio = { id: maquinaId, desde: Date.now(), comprobando: true };
        maquina = mio;
        const rival = (await otras()).find(function (o) {
            return o.maquina_id === maquinaId && _ganaOtra(o.maquina_firme, o.maquina_desde, o.ventana, mio.desde);
        }) || null;
        if (maquina === mio) maquina = rival ? previo : { id: maquinaId, desde: mio.desde };
        return rival;
    }

    /**
     * Esta ventana va a encender una luz del pick-to-light del puesto. null =
     * puede (y queda reservada hasta finReservaPtl); si no, el estado de la
     * ventana que lo está usando.
     */
    async function reclamarPtl(puestoId) {
        if (!puestoId) return null;
        const previo = ptl;
        const mio = { puesto_id: puestoId, desde: Date.now(), comprobando: true };
        ptl = mio;
        const rival = (await otras()).find(function (o) {
            return o.ptl_puesto_id === puestoId && _ganaOtra(o.ptl_firme, o.ptl_desde, o.ventana, mio.desde);
        }) || null;
        if (ptl === mio) ptl = rival ? previo : { puesto_id: puestoId, desde: mio.desde, reservado: true };
        return rival;
    }

    /** Acabado el encendido: desde aquí manda lo que haya de verdad (_hayPtlPendiente). */
    function finReservaPtl() {
        if (ptl) ptl.reservado = false;
    }

    /** Ventana que está usando el pick-to-light de ese puesto, o null. */
    async function ptlEnOtra(puestoId) {
        if (!puestoId) return null;
        return (await otras()).find(function (o) { return o.ptl_puesto_id === puestoId; }) || null;
    }

    /**
     * Lo que manda la salida del módulo a /api/sesion/operario/salir. Con
     * 'solo_esta_ventana' el servidor cierra solo el login de ESTA ventana y
     * no toca la sesión del navegador si es de otra: si no, la segunda ventana
     * al salir echaba al operario de la primera.
     * null = la salida de siempre (una sola ventana).
     */
    function cuerpoSalida() {
        const propio = _loginPropio();
        if (propio) return { login_id: propio, solo_esta_ventana: true };
        if (loginSesionAjeno) return { login_id: '', solo_esta_ventana: true };
        return null;
    }

    /** La sesión del navegador es de otra ventana: esta no la cerrará al salir. */
    function marcarSesionAjena(loginId) { loginSesionAjeno = loginId || null; }

    return {
        id: ID,
        otras: otras,
        estado: estado,
        reclamarLogin: reclamarLogin,
        reclamarMaquina: reclamarMaquina,
        maquinaEnOtra: maquinaEnOtra,
        reclamarPtl: reclamarPtl,
        ptlEnOtra: ptlEnOtra,
        finReservaPtl: finReservaPtl,
        cuerpoSalida: cuerpoSalida,
        marcarSesionAjena: marcarSesionAjena,
        soltarMaquina: function () { maquina = null; },
    };
})();
