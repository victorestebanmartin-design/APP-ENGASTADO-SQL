/* Tutoriales guiados: oscurece la pantalla, ilumina un elemento y explica.
 *
 * Es la misma pantalla de siempre: el tutorial solo se pone encima. Los pasos
 * de cada módulo están en static/js/tutoriales/<id>.js y se registran con
 *
 *   Tutorial.registrar('engastado', {
 *       titulo: 'Engastado',
 *       paginas: ['/engastado'],           // rutas donde se ofrece
 *       contexto: () => ({ login_id, operario, puesto }),   // para el registro
 *       pasos: [
 *         { el: '#selector' | () => elemento | null (centrado),
 *           titulo, texto,                 // texto admite <b> y <br>
 *           hasta: () => bool,             // espera a que pase (el operario lo hace)
 *           cierra: '#modal-x',            // espera a que esa ventana salga y se cierre
 *           clic: true,                    // atajo: avanza al pulsar el elemento
 *           opcional: true,                // si no aparece en unos segundos, se salta
 *           si: () => bool,                // solo si se cumple al llegar
 *           pagina: '/login' },            // solo en esa ruta (si no, se salta)
 *       ],
 *   });
 *
 * El paso en curso se guarda en sessionStorage: si la pantalla cambia de
 * página, el tutorial sigue donde iba. Al terminar se apunta en el registro
 * de formación (/api/formacion/completar, app/formacion.py).
 *
 * Todo va con prefijo tut- y estilos en línea, para no depender de la hoja
 * de estilos de cada pantalla; z-index por encima de cualquier modal.
 */
(function () {
    'use strict';

    const Z = 2147483000;
    const CLAVE = 'tutorial_en_curso';
    const ESPERA_ELEMENTO_MS = 6000;
    const registro = {};
    let activo = null;   // { id, def, i, timer, raf }

    // ── utilidades ──────────────────────────────────────────────────────────
    function visible(el) {
        if (!el || !el.isConnected) return false;
        if (el.closest('.hidden')) return false;
        const r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) return false;
        const st = getComputedStyle(el);
        return st.visibility !== 'hidden' && st.display !== 'none' && st.opacity !== '0';
    }

    function buscar(sel) {
        if (!sel) return null;
        if (typeof sel === 'function') { try { return sel(); } catch (e) { return null; } }
        const todos = document.querySelectorAll(sel);
        for (const el of todos) if (visible(el)) return el;
        return null;
    }

    function crear(tag, estilo, html) {
        const e = document.createElement(tag);
        if (estilo) e.style.cssText = estilo;
        if (html != null) e.innerHTML = html;
        return e;
    }

    // ── capa: hueco iluminado + bloqueos alrededor + bocadillo ─────────────
    let capa = null;
    function montarCapa() {
        if (capa) return capa;
        const raiz = crear('div', `position:fixed;inset:0;z-index:${Z};pointer-events:none;`);
        raiz.id = 'tut-capa';
        // Cuatro paneles que oscurecen y bloquean todo menos el hueco.
        const paneles = ['arriba', 'abajo', 'izq', 'der'].map(() => {
            const p = crear('div', 'position:fixed;background:rgba(15,23,42,.62);pointer-events:auto;');
            raiz.appendChild(p);
            return p;
        });
        const marco = crear('div', 'position:fixed;border:3px solid #facc15;border-radius:10px;' +
            'box-shadow:0 0 0 4px rgba(250,204,21,.35),0 0 22px rgba(250,204,21,.6);pointer-events:none;box-sizing:border-box;');
        raiz.appendChild(marco);
        const globo = crear('div', 'position:fixed;max-width:min(440px,92vw);background:#fff;color:#0f172a;' +
            'border-radius:14px;padding:16px 18px 14px;box-shadow:0 14px 40px rgba(0,0,0,.45);pointer-events:auto;' +
            'font-family:system-ui,-apple-system,"Segoe UI",sans-serif;font-size:17px;line-height:1.45;transition:top .18s,left .18s;');
        globo.setAttribute('role', 'dialog');
        globo.setAttribute('aria-live', 'polite');
        raiz.appendChild(globo);
        document.body.appendChild(raiz);
        capa = { raiz, paneles, marco, globo };
        return capa;
    }

    function quitarCapa() {
        if (capa) capa.raiz.remove();
        capa = null;
    }

    function colocar(el, dejarPasar) {
        const { paneles, marco, globo } = capa;
        const W = window.innerWidth, H = window.innerHeight;
        let r = null;
        if (el) {
            const b = el.getBoundingClientRect();
            const m = 6;
            r = { top: Math.max(0, b.top - m), left: Math.max(0, b.left - m),
                  right: Math.min(W, b.right + m), bottom: Math.min(H, b.bottom + m) };
        }
        const caja = (p, top, left, w, h) => {
            p.style.top = top + 'px'; p.style.left = left + 'px';
            p.style.width = Math.max(0, w) + 'px'; p.style.height = Math.max(0, h) + 'px';
        };
        if (!r) {
            // Sin elemento: todo oscuro y el bocadillo en el centro.
            caja(paneles[0], 0, 0, W, H);
            for (let k = 1; k < 4; k++) caja(paneles[k], 0, 0, 0, 0);
            marco.style.display = 'none';
        } else {
            caja(paneles[0], 0, 0, W, r.top);
            caja(paneles[1], r.bottom, 0, W, H - r.bottom);
            caja(paneles[2], r.top, 0, r.left, r.bottom - r.top);
            caja(paneles[3], r.top, r.right, W - r.right, r.bottom - r.top);
            marco.style.display = '';
            caja(marco, r.top, r.left, r.right - r.left, r.bottom - r.top);
        }
        // En los pasos de «hazlo tú», el hueco deja pulsar; en los de leer, no.
        marco.style.pointerEvents = dejarPasar ? 'none' : 'auto';
        marco.style.background = 'transparent';

        // Bocadillo: debajo si cabe, si no encima, si no al lado; o centrado.
        const gb = globo.getBoundingClientRect();
        let top, left;
        if (!r) {
            top = (H - gb.height) / 2; left = (W - gb.width) / 2;
        } else if (r.bottom + 14 + gb.height < H) {
            top = r.bottom + 14; left = r.left;
        } else if (r.top - 14 - gb.height > 0) {
            top = r.top - 14 - gb.height; left = r.left;
        } else if (r.right + 14 + gb.width < W) {
            top = r.top; left = r.right + 14;
        } else if (r.left - 14 - gb.width > 0) {
            top = r.top; left = r.left - 14 - gb.width;
        } else {
            top = H - gb.height - 12; left = (W - gb.width) / 2;
        }
        globo.style.top = Math.max(8, Math.min(top, H - gb.height - 8)) + 'px';
        globo.style.left = Math.max(8, Math.min(left, W - gb.width - 8)) + 'px';
    }

    // ── pasos ───────────────────────────────────────────────────────────────
    function guardar() {
        if (!activo) { sessionStorage.removeItem(CLAVE); return; }
        sessionStorage.setItem(CLAVE, JSON.stringify({ id: activo.id, i: activo.i }));
    }

    function pintarGlobo(paso, i, total, esperando, aviso) {
        const { globo } = capa;
        const accion = paso.hasta || paso.clic || paso.cierra;
        globo.innerHTML = '';
        const cab = crear('div', 'display:flex;align-items:center;gap:8px;margin-bottom:6px;');
        cab.appendChild(crear('span', 'font-size:12px;font-weight:700;color:#64748b;letter-spacing:.04em;',
            `PASO ${i + 1} DE ${total}`));
        cab.appendChild(crear('span', 'flex:1'));
        const cerrar = crear('button', 'border:0;background:none;font-size:22px;line-height:1;cursor:pointer;color:#94a3b8;padding:0 2px;', '&times;');
        cerrar.title = 'Salir del tutorial';
        cerrar.onclick = () => salir(true);
        cab.appendChild(cerrar);
        globo.appendChild(cab);
        if (paso.titulo) globo.appendChild(crear('div', 'font-weight:700;font-size:19px;margin-bottom:4px;', paso.titulo));
        globo.appendChild(crear('div', '', paso.texto || ''));
        if (aviso) globo.appendChild(crear('div', 'margin-top:8px;font-size:14px;color:#92400e;background:#fef3c7;border-radius:8px;padding:6px 10px;', aviso));
        if (accion) {
            globo.appendChild(crear('div', 'margin-top:10px;font-size:14.5px;font-weight:600;color:#1d4ed8;',
                esperando ? '👆 Hazlo tú en la pantalla: el tutorial sigue solo.' : ''));
        }
        const pie = crear('div', 'display:flex;gap:8px;margin-top:12px;align-items:center;');
        if (i > 0 && !paso.sinAtras) {
            const atras = crear('button', 'padding:9px 14px;border-radius:8px;border:1.5px solid #cbd5e1;background:#fff;font-size:15px;cursor:pointer;', '◀ Atrás');
            atras.onclick = () => ir(i - 1, -1);
            pie.appendChild(atras);
        }
        pie.appendChild(crear('span', 'flex:1'));
        const sig = crear('button', 'padding:10px 18px;border-radius:8px;border:0;font-size:16px;font-weight:700;cursor:pointer;' +
            (accion ? 'background:#e2e8f0;color:#475569;' : 'background:#1d4ed8;color:#fff;'),
            i === total - 1 ? '✅ Terminar' : (accion ? 'Saltar este paso ▶' : 'Siguiente ▶'));
        sig.onclick = () => ir(i + 1, 1);
        pie.appendChild(sig);
        globo.appendChild(pie);
        if (!accion) setTimeout(() => sig.focus(), 0);
    }

    function pararEspera() {
        if (!activo) return;
        clearInterval(activo.timer);
        cancelAnimationFrame(activo.raf);
        if (activo.quitarClic) activo.quitarClic();
        activo.timer = activo.raf = activo.quitarClic = null;
    }

    function ir(i, sentido) {
        if (!activo) return;
        pararEspera();
        const pasos = activo.def.pasos;
        // Saltar los pasos condicionales que no tocan.
        const noToca = p => (p.si && !safe(p.si)) || (p.pagina && p.pagina !== location.pathname);
        while (i >= 0 && i < pasos.length && noToca(pasos[i])) i += (sentido || 1);
        if (i >= pasos.length) return terminar();
        if (i < 0) i = 0;
        activo.i = i;
        guardar();
        mostrar(pasos[i], i, pasos.length);
    }

    function safe(fn) { try { return !!fn(); } catch (e) { return false; } }

    function mostrar(paso, i, total) {
        montarCapa();
        const accion = !!(paso.hasta || paso.clic || paso.cierra);
        const inicio = Date.now();
        let el = null, avisado = false;

        function ciclo() {
            if (!activo || activo.i !== i) return;
            if (paso.el) {
                const nuevo = buscar(paso.el);
                if (nuevo !== el) {
                    el = nuevo;
                    if (el && el.scrollIntoView) {
                        const b = el.getBoundingClientRect();
                        if (b.top < 0 || b.bottom > window.innerHeight) el.scrollIntoView({ block: 'center', behavior: 'smooth' });
                    }
                    pintarGlobo(paso, i, total, accion && !!el,
                        el ? null : 'Esperando a que aparezca en la pantalla…');
                    if (paso.clic && el) engancharClic(el);
                }
                if (!el && !avisado && Date.now() - inicio > ESPERA_ELEMENTO_MS) {
                    avisado = true;
                    if (paso.opcional) return ir(i + 1, 1);
                    pintarGlobo(paso, i, total, false,
                        'No lo veo en la pantalla ahora mismo. Puedes seguir con «Saltar este paso».');
                }
            }
            colocar(el, accion);
            activo.raf = requestAnimationFrame(ciclo);
        }

        pintarGlobo(paso, i, total, accion && !paso.el, paso.el ? 'Esperando a que aparezca en la pantalla…' : null);
        if (!paso.el) el = null;
        activo.raf = requestAnimationFrame(ciclo);
        if (paso.hasta || paso.cierra) {
            // «cierra»: la ventana tiene que haberse visto abierta; si no, un
            // modal que aún no ha salido contaría como ya cerrado.
            let vista = paso.cierra ? visible(document.querySelector(paso.cierra)) : false;
            activo.timer = setInterval(() => {
                if (!activo || activo.i !== i) return;
                if (paso.cierra) {
                    const abierta = visible(document.querySelector(paso.cierra));
                    if (abierta) { vista = true; return; }
                    if (vista) return ir(i + 1, 1);
                }
                if (paso.hasta && safe(paso.hasta)) ir(i + 1, 1);
            }, 150);
        }
    }

    function engancharClic(el) {
        if (activo.quitarClic) activo.quitarClic();
        const i = activo.i;
        // En captura y sin pararlo: el botón hace lo suyo y el tutorial avanza.
        const h = () => setTimeout(() => { if (activo && activo.i === i) ir(i + 1, 1); }, 250);
        el.addEventListener('click', h, true);
        activo.quitarClic = () => el.removeEventListener('click', h, true);
    }

    function salir(preguntar) {
        if (preguntar && !confirm('¿Salir del tutorial? Puedes volver a empezarlo con el botón «?».')) return;
        pararEspera();
        activo = null;
        guardar();
        quitarCapa();
    }

    async function terminar() {
        const def = activo.def, id = activo.id;
        pararEspera();
        activo = null;
        guardar();
        montarCapa();
        let ctx = {};
        try { ctx = (def.contexto && def.contexto()) || {}; } catch (e) { ctx = {}; }
        let nota = '';
        try {
            const r = await fetch('/api/formacion/completar', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(Object.assign({ tutorial: id }, ctx)),
            });
            const d = await r.json().catch(() => ({}));
            nota = r.ok
                ? `Queda apuntado en tu registro de formación, ${esc(d.registro.operario_nombre)}.`
                : `⚠️ No se ha podido apuntar: ${esc(d.error || 'error del servidor')}.` + (d.consejo ? ' ' + esc(d.consejo) : '');
        } catch (e) {
            nota = '⚠️ No se ha podido apuntar (sin conexión con el servidor).';
        }
        const { globo } = capa;
        globo.innerHTML = '';
        globo.appendChild(crear('div', 'font-size:40px;text-align:center;', '🎓'));
        globo.appendChild(crear('div', 'font-weight:700;font-size:20px;text-align:center;margin:4px 0 8px;', '¡Tutorial terminado!'));
        globo.appendChild(crear('div', 'text-align:center;', (def.despedida || '') + (nota ? '<br><br>' + nota : '')));
        const ok = crear('button', 'display:block;margin:14px auto 0;padding:10px 26px;border-radius:8px;border:0;background:#16a34a;color:#fff;font-size:16px;font-weight:700;cursor:pointer;', 'Cerrar');
        ok.onclick = quitarCapa;
        globo.appendChild(ok);
        colocar(null, false);
    }

    function esc(t) {
        return String(t ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }

    // ── API pública ─────────────────────────────────────────────────────────
    function registrar(id, def) { registro[id] = def; }

    function iniciar(id, desde) {
        const def = registro[id];
        if (!def) return false;
        if (activo) salir(false);
        activo = { id, def, i: 0 };
        ir(desde || 0, 1);
        return true;
    }

    function delaPagina() {
        const ruta = location.pathname;
        return Object.keys(registro).filter(id =>
            (registro[id].paginas || []).some(p => ruta === p || ruta.startsWith(p + '/')));
    }

    // Si la pantalla cambió de página a mitad de tutorial, seguir.
    function reanudar() {
        let guardado = null;
        try { guardado = JSON.parse(sessionStorage.getItem(CLAVE) || 'null'); } catch (e) { guardado = null; }
        if (guardado && registro[guardado.id] && !activo) {
            activo = { id: guardado.id, def: registro[guardado.id], i: guardado.i };
            ir(guardado.i, 1);
        }
    }

    window.addEventListener('keydown', e => {
        if (e.key === 'Escape' && activo) salir(true);
    });

    window.Tutorial = { registrar, iniciar, delaPagina, reanudar, salir: () => salir(false),
                        get activo() { return activo ? activo.id : null; } };
})();
