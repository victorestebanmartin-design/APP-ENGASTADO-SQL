// Admin -> Pick-to-light: bloques de entradas, uno por multiplexor MCP23017.
//
// El bloque lo fija la direccion I2C (0x20 = master, 0x21 = slave 1...). Cada
// bloque es la lista de entradas (1..16) en el orden de sus LEDs; las que no
// estan, deshabilitadas y sin LED. Ver esp32/lib/gavetas.py y la seccion de
// bloques de app/routes/pick_to_light.py.
//
// Usa las utilidades de admin-ptl.js (window._ptl), que va cargado antes.

(function () {
    var DIR_MASTER = 0x20;
    var ENTRADAS = 16;
    var BLOQUES_MAX = 8;
    var SONDEO_MS = 350;

    var _bloques = [];        // borrador: [[entradas en orden de LED], ...]
    var _detectadas = null;   // {direccion: true} de la ultima deteccion, o null
    var _pendiente = null;    // bloques a la espera de confirmar el aviso de cambios
    // Modo aprender en marcha, o null:
    // ver ptlAprenderEmpezar (fase: tamano, confirmar, encendiendo, esperar, repetir, logica, fin)
    var _aprender = null;

    // ── Utilidades ───────────────────────────────────────────────────────

    function esc(s) { return _dispEsc(s); }
    function nombre(i) { return i === 0 ? 'MASTER' : 'SLAVE ' + i; }
    function dirHex(i) { return '0x' + (DIR_MASTER + i).toString(16).toUpperCase(); }
    function pin(e) { return e <= 8 ? 'GPA' + (e - 1) : 'GPB' + (e - 9); }
    function enOrden() { var l = []; for (var e = 1; e <= ENTRADAS; e++) l.push(e); return l; }
    function msg(texto, ok) { _ptl.mensaje('ptl-bloques-msg', texto, ok); }

    /** LEDs de los bloques anteriores: el primer LED del bloque i es este + 1. */
    function inicio(i) {
        var n = 0;
        for (var k = 0; k < i; k++) n += _bloques[k].length;
        return n;
    }

    function total() { return inicio(_bloques.length); }

    function boton(texto, accion, deshabilitado, titulo) {
        return '<button type="button" class="btn-secondary" onclick="' + accion + '"' +
            (deshabilitado ? ' disabled' : '') + (titulo ? ' title="' + esc(titulo) + '"' : '') +
            ' style="font-size:0.84em;padding:5px 10px;margin:0;">' + texto + '</button>';
    }

    function limpiarCambios() {
        _pendiente = null;
        var caja = document.getElementById('ptl-bloques-cambios');
        if (caja) caja.innerHTML = '';
    }

    function ocupado() {
        if (!_ptl.lector()) { alert('Selecciona primero un lector.'); return true; }
        if (_aprender) { alert('Termina o cancela primero el modo aprender.'); return true; }
        if (_ptl.corrEnMarcha()) { alert('Termina o cancela la comprobación de correspondencia primero.'); return true; }
        return false;
    }

    // ── Pintar ───────────────────────────────────────────────────────────

    function render() {
        var cont = document.getElementById('ptl-bloques');
        if (!cont) return;
        if (!_ptl.lector()) { cont.innerHTML = ''; return; }
        cont.innerHTML = _bloques.map(renderBloque).join('');
    }

    function conSensor(entradas) { return entradas.filter(function (e) { return e > 0; }).length; }

    function renderBloque(entradas, i) {
        var desde = inicio(i) + 1;
        var rango = entradas.length
            ? 'LEDs ' + desde + '–' + (desde + entradas.length - 1)
            : 'sin LEDs';
        var sinSensor = entradas.length - conSensor(entradas);
        var deteccion = '';
        if (_detectadas) {
            deteccion = _detectadas[DIR_MASTER + i]
                ? ' <span style="color:#4ade80;">✅ responde</span>'
                : ' <span style="color:#f87171;">⚠ no detectado</span>';
        }
        var bloqueado = !!_aprender;
        var html = '<div style="border:1px solid #334155;border-radius:10px;padding:10px 12px;margin-top:10px;">' +
            '<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;">' +
            '<div style="font-size:0.92em;"><strong style="color:#f1f5f9;">' + nombre(i) + '</strong> ' +
            '<span style="color:#64748b;">' + dirHex(i) + '</span> · ' +
            '<span style="color:#cbd5e1;">' + rango + '</span>' +
            (sinSensor ? ' · <span style="color:#fbbf24;">' + sinSensor + ' sin sensor</span>' : '') +
            deteccion + '</div>' +
            '<div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">' +
            '<label style="font-size:0.84em;color:#cbd5e1;" title="Cuántos LEDs hay montados en este bloque. ' +
            'Es lo único que cambia la numeración de los bloques siguientes">Nº LEDs ' +
            '<input type="number" min="0" max="16" value="' + entradas.length + '"' + (bloqueado ? ' disabled' : '') +
            ' onchange="ptlBloqueTamano(' + i + ',this.value)" style="width:52px;background:#0f172a;color:#f1f5f9;' +
            'border:1px solid #334155;border-radius:6px;padding:3px 4px;"></label>' +
            boton('🎓 Aprender orden', 'ptlAprenderEmpezar(' + i + ')', bloqueado,
                  'Asistente: cuántos LEDs tiene el bloque y, LED a LED, qué entrada y qué lógica lleva') +
            boton('1→16 En orden', 'ptlBloqueEnOrden(' + i + ')', bloqueado,
                  'Pone las entradas de menor a mayor; los LEDs sin sensor se quedan donde están') +
            (i > 0 && i === _bloques.length - 1
                ? boton('✕ Quitar', 'ptlBloqueQuitar(' + i + ')', bloqueado) : '') +
            '</div></div>';

        if (_aprender && _aprender.bloque === i) html += renderAprender();

        html += '<div style="font-size:0.8em;color:#94a3b8;margin:10px 0 4px;">' +
            'Entradas del multiplexor. Pincha una en uso para dejar de usarla (su LED se queda, sin sensor, ' +
            'y los demás no se mueven); pincha una libre para dársela al primer LED sin sensor:</div>' +
            '<div style="display:flex;flex-wrap:wrap;gap:4px;">';
        for (var e = 1; e <= ENTRADAS; e++) {
            var pos = entradas.indexOf(e);
            var on = pos >= 0;
            html += '<button type="button" onclick="ptlBloqueEntrada(' + i + ',' + e + ')"' +
                (bloqueado ? ' disabled' : '') +
                ' title="' + (on ? 'Entrada ' + e + ' → LED ' + (desde + pos) + '. Pincha para no usarla'
                                 : 'Entrada ' + e + ' sin usar. Pincha para usarla') + '"' +
                ' style="width:62px;padding:4px 0;border-radius:8px;cursor:pointer;line-height:1.35;' +
                'font-size:0.74em;border:2px solid ' + (on ? '#4ade80' : '#334155') + ';' +
                'background:' + (on ? 'rgba(74,222,128,.12)' : '#0f172a') + ';' +
                'color:' + (on ? '#e2e8f0' : '#475569') + ';">' +
                '<b>E' + e + '</b><br>' + pin(e) + '<br>' + (on ? 'LED ' + (desde + pos) : '—') +
                '</button>';
        }
        html += '</div>';

        if (entradas.length) {
            html += '<div style="font-size:0.8em;color:#94a3b8;margin:10px 0 4px;">' +
                'Qué entrada lee cada LED (si eliges una ya usada, se intercambian):</div>' +
                '<div style="display:flex;flex-wrap:wrap;gap:6px;">';
            entradas.forEach(function (entrada, pos) {
                var opciones = '<option value="0"' + (entrada ? '' : ' selected') + '>— sin sensor</option>';
                for (var x = 1; x <= ENTRADAS; x++) {
                    opciones += '<option value="' + x + '"' + (x === entrada ? ' selected' : '') + '>E' + x +
                        ' · ' + pin(x) + (entradas.indexOf(x) < 0 ? ' (libre)' : '') + '</option>';
                }
                html += '<label style="display:flex;align-items:center;gap:4px;font-size:0.8em;' +
                    'color:#cbd5e1;background:' + (entrada ? '#1e293b' : 'rgba(245,158,11,.12)') + ';' +
                    'border-radius:8px;padding:3px 6px;">LED ' + (desde + pos) +
                    ' <select onchange="ptlBloqueLed(' + i + ',' + pos + ',this.value)"' +
                    (bloqueado ? ' disabled' : '') +
                    ' style="background:#0f172a;color:#f1f5f9;border:1px solid #334155;border-radius:6px;' +
                    'padding:2px 4px;font-size:0.95em;">' + opciones + '</select></label>';
            });
            html += '</div>';
        }
        return html + '</div>';
    }

    // renderAprender: ver el modo aprender, mas abajo.

    // ── Cargar ───────────────────────────────────────────────────────────

    window.ptlBloquesCargar = async function () {
        ptlAprenderCancelar();
        limpiarCambios();
        _bloques = [];
        _detectadas = null;
        msg('', null);
        var device = _ptl.lector();
        if (!device) { render(); return; }
        try {
            var resp = await fetch('/api/pick-to-light/bloques/config?device_id=' + encodeURIComponent(device));
            var d = await resp.json();
            if (device !== _ptl.lector()) return;   // se cambio de lector mientras tanto
            if (!d.success) { msg(d.message || 'Error', false); render(); return; }
            _bloques = (d.bloques || []).map(function (b) { return b.slice(); });
            if (!_bloques.length) _bloques = [enOrden()];
            var texto = d.configurado
                ? 'Esta placa usa bloques: ' + total() + ' LEDs en ' + _bloques.length + ' multiplexor(es).'
                : 'Esta placa aún no usa bloques. Se enseña cómo lee ahora (16 por multiplexor, en orden' +
                  ((d.ignorar || []).length ? '; los canales que tenía como «sin cablear» salen como LED sin sensor' : '') +
                  '). Al guardar empieza a usarlos.';
            if (!d.fw_soporta) {
                texto = '⚠ La placa tiene el firmware ' + (d.fw || 'desconocido') + ' y los bloques necesitan el ' +
                    d.fw_bloques + ' o uno posterior: actualízala antes de guardar. ' + texto;
            }
            msg(texto, d.fw_soporta ? null : false);
        } catch (e) {
            msg('Error de red', false);
        }
        render();
    };

    // ── Editar ───────────────────────────────────────────────────────────

    // Ninguna de estas cambia el número de LEDs: eso solo ptlBloqueTamano.
    window.ptlBloqueEntrada = function (i, e) {
        if (_aprender) return;
        var lista = _bloques[i];
        var pos = lista.indexOf(e);
        if (pos >= 0) {
            lista[pos] = 0;            // su LED sigue, sin sensor: nadie se renumera
        } else {
            var hueco = lista.indexOf(0);
            if (hueco < 0) {
                alert('Todos los LEDs de ' + nombre(i) + ' ya tienen entrada. Para usar la E' + e +
                      ', elígela en el LED que toque, o sube el Nº de LEDs del bloque.');
                return;
            }
            lista[hueco] = e;
        }
        limpiarCambios();
        render();
    };

    window.ptlBloqueTamano = function (i, valor) {
        if (_aprender) return;
        var n = parseInt(valor, 10);
        var lista = _bloques[i];
        if (!(n >= 0 && n <= ENTRADAS)) { render(); return; }
        if (n < lista.length) {
            lista.length = n;
        } else {
            for (var e = 1; e <= ENTRADAS && lista.length < n; e++) {
                if (lista.indexOf(e) < 0) lista.push(e);
            }
        }
        limpiarCambios();
        render();
    };

    window.ptlBloqueLed = function (i, pos, valor) {
        if (_aprender) return;
        var lista = _bloques[i];
        var e = parseInt(valor, 10);
        var otra = e ? lista.indexOf(e) : -1;
        if (otra >= 0) lista[otra] = lista[pos];   // ya la usaba otro LED: se intercambian
        lista[pos] = e;
        limpiarCambios();
        render();
    };

    window.ptlBloqueEnOrden = function (i) {
        if (_aprender) return;
        var lista = _bloques[i];
        var usadas = lista.filter(function (e) { return e > 0; }).sort(function (x, y) { return x - y; });
        for (var p = 0, k = 0; p < lista.length; p++) {
            if (lista[p]) lista[p] = usadas[k++];   // los sin sensor no se mueven
        }
        limpiarCambios();
        render();
    };

    window.ptlBloquesAnadir = function () {
        if (ocupado()) return;
        if (_bloques.length >= BLOQUES_MAX) {
            alert('Como mucho ' + BLOQUES_MAX + ' multiplexores (direcciones 0x20 a 0x27).');
            return;
        }
        _bloques.push(enOrden());
        limpiarCambios();
        render();
        msg('Añadido ' + nombre(_bloques.length - 1) + ' (' + dirHex(_bloques.length - 1) +
            '). Ajusta sus entradas y pulsa Guardar y aplicar.', null);
    };

    window.ptlBloqueQuitar = function (i) {
        if (ocupado()) return;
        if (!confirm('¿Quitar ' + nombre(i) + ' (' + dirHex(i) + ')? Sus ' + _bloques[i].length +
                     ' LEDs dejarán de contarse al guardar.')) return;
        _bloques.splice(i, 1);
        limpiarCambios();
        render();
    };

    window.ptlBloquesDetectar = async function () {
        if (ocupado()) return;
        msg('Preguntando a la placa qué multiplexores tiene…', null);
        var d;
        try {
            d = await _ptl.post('/api/pick-to-light/test/entradas', _ptl.payload({}));
        } catch (e) {
            msg('Error de red', false);
            return;
        }
        if (!d || !d.success || d.ok === false) {
            msg((d && (d.message || d.error)) || 'La placa no contesta', false);
            return;
        }
        if (!d.entradas) {
            msg('La placa no sabe contestar a esto: actualiza su firmware.', false);
            return;
        }
        _detectadas = {};
        var nombres = [];
        var fuera = [];
        d.entradas.forEach(function (x) {
            _detectadas[x.dir] = true;
            var i = x.dir - DIR_MASTER;
            var txt = '0x' + x.dir.toString(16).toUpperCase() + (i >= 0 && i < BLOQUES_MAX ? ' (' + nombre(i) + ')' : '');
            if (x.bits === null || x.bits === undefined) txt += ' sin lectura';
            nombres.push(txt);
            if (i >= _bloques.length) fuera.push(txt);
        });
        var texto = nombres.length ? 'Responden: ' + nombres.join(', ') + '.' : 'No responde ningún multiplexor.';
        if (fuera.length) texto += ' Sin bloque todavía: ' + fuera.join(', ') + ' (pulsa ➕ Añadir slave).';
        msg(texto, nombres.length ? true : false);
        render();
    };

    // ── Guardar ──────────────────────────────────────────────────────────

    async function enviar(bloques, confirmar) {
        msg('Guardando…', null);
        try {
            var resp = await fetch('/api/pick-to-light/bloques/config', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ device_id: _ptl.lector(), bloques: bloques, confirmar: !!confirmar })
            });
            var d = await resp.json();
            if (resp.status === 409 && d.requiere_confirmacion) {
                _pendiente = bloques;
                mostrarCambios(d);
                msg(d.message, false);
                return;
            }
            if (!d.success) { msg(d.message || 'Error', false); return; }
            limpiarCambios();
            _bloques = (d.bloques || []).map(function (b) { return b.slice(); });
            if (!_bloques.length) _bloques = [enOrden()];
            render();
            msg((d.bloques || []).length
                ? 'Guardado: ' + d.total + ' LEDs. ' + (d.message || '')
                : 'La placa vuelve a leer 16 por multiplexor. ' + (d.message || ''), true);
            _ptl.log('Bloques: ' + JSON.stringify(d.bloques || []) +
                     (d.aplicado ? ' (aplicado ya)' : ' (pendiente del sondeo)'));
            _ptl.recargarMapa();
        } catch (e) {
            msg('Error de red', false);
        }
    }

    function mostrarCambios(d) {
        var caja = document.getElementById('ptl-bloques-cambios');
        if (!caja) return;
        var filas = (d.cambios || []).map(function (c) {
            return '<tr><td style="padding:3px 8px;">LED ' + c.led + '</td>' +
                '<td style="padding:3px 8px;">' + esc(c.terminal) + (c.tipo === 'herramienta' ? ' 🔧' : '') + '</td>' +
                '<td style="padding:3px 8px;color:#94a3b8;">' + esc(c.antes) + '</td>' +
                '<td style="padding:3px 8px;color:' + (c.desaparece ? '#f87171' : '#fbbf24') + ';">' +
                (c.desaparece ? 'deja de existir' : esc(c.despues)) + '</td></tr>';
        }).join('');
        caja.innerHTML = '<div style="margin-top:10px;border:1px solid #f59e0b;border-radius:10px;' +
            'padding:10px 12px;background:rgba(245,158,11,.08);">' +
            '<div style="color:#fbbf24;font-weight:600;margin-bottom:4px;">⚠ ' + esc(d.message) + '</div>' +
            '<div style="font-size:0.85em;color:#cbd5e1;margin-bottom:8px;">Cada terminal sigue en su número ' +
            'de LED y su luz no se mueve, pero su gaveta pasa a leerse en otro sitio. No se cambia ninguna ' +
            'asignación: si alguna queda mal, corrígela luego en el mapa de canales.</div>' +
            '<div style="overflow-x:auto;"><table style="font-size:0.85em;color:#e2e8f0;border-collapse:collapse;">' +
            '<tr style="color:#94a3b8;text-align:left;"><th style="padding:3px 8px;">LED</th>' +
            '<th style="padding:3px 8px;">Asignado a</th><th style="padding:3px 8px;">Antes</th>' +
            '<th style="padding:3px 8px;">Ahora</th></tr>' + filas + '</table></div>' +
            '<div style="display:flex;gap:6px;margin-top:10px;flex-wrap:wrap;">' +
            '<button type="button" class="btn-primary" onclick="ptlBloquesConfirmar()">Guardar igualmente</button>' +
            '<button type="button" class="btn-secondary" onclick="ptlBloquesNoConfirmar()">Cancelar</button>' +
            '</div></div>';
    }

    window.ptlBloquesGuardar = async function () {
        if (ocupado()) return;
        if (!total() && !confirm('Ningún bloque tiene entradas habilitadas: la placa se quedará sin gavetas. ¿Seguir?')) return;
        limpiarCambios();
        await enviar(_bloques.map(function (b) { return b.slice(); }), false);
    };

    window.ptlBloquesQuitar = async function () {
        if (ocupado()) return;
        if (!confirm('¿Volver a leer como siempre, 16 gavetas por multiplexor y en orden?')) return;
        limpiarCambios();
        await enviar([], false);
    };

    window.ptlBloquesConfirmar = async function () {
        if (!_pendiente) return;
        await enviar(_pendiente, true);
    };

    window.ptlBloquesNoConfirmar = function () {
        limpiarCambios();
        msg('No se ha guardado nada.', null);
    };

    // ── Modo aprender (asistente) ────────────────────────────────────────
    //
    // 1. Pregunta cuántos LEDs tiene el bloque: el resto de entradas quedan
    //    deshabilitadas. Se guarda ya (con su aviso si mueve terminales), así
    //    los LEDs de los bloques siguientes no cambian durante el aprendizaje.
    // 2. Para cada LED: lo enciende y espera a que cambie una entrada que aún
    //    no tenga LED. Pide moverla MOVIMIENTOS veces en total para asegurar;
    //    si mientras tanto se mueve otra, empieza ese LED otra vez.
    // 3. Pregunta si la gaveta está dentro o fuera: con lo que lee la entrada
    //    en ese momento sale su lógica.
    // 4. Graba (bloques + lógica) y pasa al LED siguiente.
    //
    // Los LEDs que aún no se han aprendido conservan una entrada de relleno
    // (las libres, en orden), para que el bloque tenga siempre su tamaño.

    var MOVIMIENTOS = 4;   // sacar, meter, sacar, meter

    function bitDe(bits, e) { return (bits >> (e - 1)) & 1; }

    /** {bits} del multiplexor del bloque, o {error, fatal} si no se puede seguir. */
    function bitsDelBloque(d, bloque) {
        if (!d || !d.success || d.ok === false) {
            return { fatal: true, error: 'No se pudo leer la placa: ' + ((d && (d.message || d.error)) || 'sin respuesta') };
        }
        if (!d.entradas) {
            return { fatal: true, error: 'La placa no entiende el modo aprender: actualiza su firmware.' };
        }
        var fila = d.entradas.filter(function (x) { return x.dir === DIR_MASTER + bloque; })[0];
        if (!fila) {
            return { fatal: true, error: 'El multiplexor ' + dirHex(bloque) + ' (' + nombre(bloque) +
                     ') no está en el bus. Revisa sus puentes A0-A2 y el cable.' };
        }
        if (fila.bits === null || fila.bits === undefined) {
            return { fatal: false, error: 'El multiplexor ' + dirHex(bloque) + ' no ha contestado esta vez.' };
        }
        return { bits: fila.bits };
    }

    /** Entradas que ya tienen LED aprendido en este bloque. */
    function aprendidas(a) {
        var lista = _bloques[a.bloque];
        return lista.filter(function (e, p) { return a.aprendido[p]; });
    }

    function panel(titulo, cuerpo, botones) {
        return '<div style="margin-top:10px;padding:12px 14px;border-radius:10px;' +
            'background:rgba(59,130,246,.1);border:1px solid #3b82f6;">' +
            '<div style="color:#93c5fd;font-weight:600;font-size:1.02em;">🎓 ' + titulo + '</div>' +
            '<div style="font-size:0.9em;color:#e2e8f0;margin:6px 0 10px;line-height:1.45;">' + cuerpo + '</div>' +
            '<div style="display:flex;gap:6px;flex-wrap:wrap;">' + botones + '</div></div>';
    }

    function botonGrande(texto, accion, color) {
        return '<button type="button" onclick="' + accion + '" style="font-size:1em;padding:9px 16px;' +
            'border-radius:8px;cursor:pointer;font-weight:600;border:2px solid ' + color + ';' +
            'background:' + color + '22;color:#f1f5f9;">' + texto + '</button>';
    }

    function progreso(a) {
        var desde = inicio(a.bloque) + 1;
        var lista = _bloques[a.bloque];
        var celdas = '';
        for (var p = 0; p < a.n; p++) {
            var actual = p === a.pos && a.fase !== 'fin';
            var hecho = a.aprendido[p];
            var e = lista[p];
            celdas += '<span title="' + (hecho ? 'Aprendido' : 'Sin aprender') + '" style="display:inline-block;' +
                'min-width:54px;text-align:center;padding:3px 4px;border-radius:6px;font-size:0.78em;' +
                'border:2px solid ' + (actual ? '#22c55e' : hecho ? '#3b82f6' : '#334155') + ';' +
                'color:' + (hecho || actual ? '#e2e8f0' : '#64748b') + ';">LED ' + (desde + p) + '<br>' +
                (hecho ? 'E' + e + (a.logica[e] === 1 ? ' ⇅' : '') : actual ? '▶' : a.saltado[p] ? 'sin sensor' : '·') +
                '</span>';
        }
        return '<div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:8px;">' + celdas + '</div>';
    }

    function renderAprender() {
        var a = _aprender;
        var titulo = 'Aprender ' + nombre(a.bloque) + ' (' + dirHex(a.bloque) + ')';
        var cancelar = boton('✕ Salir', 'ptlAprenderCancelar()', false);
        var led = inicio(a.bloque) + a.pos + 1;
        var aviso = a.aviso ? '<div style="color:#fbbf24;margin-bottom:6px;">⚠ ' + esc(a.aviso) + '</div>' : '';

        if (a.fase === 'tamano') {
            return panel(titulo + ' · paso 1',
                '¿Cuántos LEDs (gavetas) tiene este bloque? Las entradas que sobren se deshabilitan y ' +
                'sus LEDs no se cuentan.<br><br>' +
                '<input id="ptl-aprender-n" type="number" min="1" max="16" value="' + a.n + '" ' +
                'onkeydown="if(event.key===\'Enter\')ptlAprenderTamano()" ' +
                'style="width:80px;font-size:1.2em;padding:6px;background:#0f172a;color:#f1f5f9;' +
                'border:1px solid #3b82f6;border-radius:8px;text-align:center;"> LEDs de 16',
                botonGrande('Empezar ▶', 'ptlAprenderTamano()', '#22c55e') + cancelar);
        }
        if (a.fase === 'guardando') {
            return panel(titulo, 'Guardando el tamaño del bloque…', cancelar);
        }
        if (a.fase === 'confirmar') {
            var filas = (a.cambios.cambios || []).map(function (c) {
                return '<li>LED ' + c.led + ' · ' + esc(c.terminal) + (c.tipo === 'herramienta' ? ' 🔧' : '') +
                    ': ' + esc(c.antes) + ' → ' + (c.desaparece ? '<b style="color:#f87171;">deja de existir</b>'
                                                       : esc(c.despues)) + '</li>';
            }).join('');
            return panel(titulo,
                '<span style="color:#fbbf24;">⚠ ' + esc(a.cambios.message) + '</span>' +
                '<ul style="margin:6px 0 0 18px;padding:0;">' + filas + '</ul>' +
                '<div style="color:#94a3b8;margin-top:6px;">No se mueve ninguna asignación: si alguna queda mal, ' +
                'corrígela luego en el mapa de canales.</div>',
                botonGrande('Seguir igualmente', 'ptlAprenderSeguir()', '#f59e0b') + cancelar);
        }
        if (a.fase === 'fin') {
            return panel(titulo + ' · terminado', a.resumen || '', boton('Cerrar', 'ptlAprenderCerrar()', false));
        }

        var cuerpo, botones = '';
        if (a.fase === 'encendiendo') {
            cuerpo = 'Encendiendo el LED ' + led + '…';
        } else if (a.fase === 'esperar') {
            cuerpo = aviso + '<b style="font-size:1.1em;">LED ' + led + ' encendido en verde.</b><br>' +
                'Saca (o mete) su gaveta. En cuanto se mueva una entrada, la apunto.';
        } else if (a.fase === 'repetir') {
            var hechos = '';
            for (var k = 0; k < MOVIMIENTOS; k++) hechos += k < a.cuenta ? '🟢' : '⚪';
            cuerpo = aviso + '<b style="font-size:1.1em;">Detectada la entrada E' + a.candidata + ' (' + pin(a.candidata) +
                ').</b><br>Para asegurar, sigue sacando y metiendo la misma gaveta, despacio: ' +
                '<span style="font-size:1.2em;letter-spacing:2px;">' + hechos + '</span> ' +
                a.cuenta + ' de ' + MOVIMIENTOS + ' movimientos.';
            botones = boton('↺ No era esa', 'ptlAprenderOtraVez()', false, 'Vuelve a esperar un cambio para este LED');
        } else if (a.fase === 'logica') {
            cuerpo = '<b style="font-size:1.1em;">LED ' + led + ' = entrada E' + a.candidata + ' (' + pin(a.candidata) +
                ') ✔</b><br>Última pregunta: ¿cómo está <b>ahora</b> esa gaveta? ' +
                '<span style="color:#94a3b8;">(la entrada lee ' + bitDe(a.bits, a.candidata) + ')</span>';
            botones = botonGrande('📥 Está DENTRO', 'ptlAprenderLogica(true)', '#22c55e') +
                botonGrande('📤 Está FUERA', 'ptlAprenderLogica(false)', '#f59e0b');
        }
        botones += boton('⏭ Sin sensor', 'ptlAprenderSaltar()', false,
                         'Este LED no tiene micro (o no va bien): se queda en su sitio sin leerse, y los demás no se mueven') +
            boton('↶ LED anterior', 'ptlAprenderDeshacer()', a.pos === 0) +
            boton('■ Terminar aquí', 'ptlAprenderTerminar()', false,
                  'Lo aprendido ya está guardado; los LEDs que falten se quedan como están') + cancelar;
        return panel(titulo + ' · LED ' + (a.pos + 1) + ' de ' + a.n, cuerpo + progreso(a), botones);
    }

    window.ptlAprenderEmpezar = function (i) {
        if (ocupado()) return;
        limpiarCambios();
        msg('', null);
        _aprender = {
            device: _ptl.lector(), bloque: i, fase: 'tamano',
            n: _bloques[i].length || ENTRADAS, original: _bloques[i].slice(), guardado: false,
            pos: 0, aprendido: [], saltado: [], logica: {}, candidata: null, cuenta: 0,
            ultimo: null, bits: 0, aviso: '', timer: null, turno: 0, cola: Promise.resolve(), cambios: null
        };
        render();
        var campo = document.getElementById('ptl-aprender-n');
        if (campo) { campo.focus(); campo.select(); }
    };

    /** PUT de los bloques con la lógica aprendida hasta ahora. Devuelve {status, d}. */
    async function guardarAprendido(a, confirmar) {
        var logica = [];
        _bloques[a.bloque].forEach(function (e, p) {
            if (a.aprendido[p] && a.logica[e] !== undefined) {
                logica.push({ bloque: a.bloque, entrada: e, dentro: a.logica[e] });
            }
        });
        var resp = await fetch('/api/pick-to-light/bloques/config', {
            method: 'PUT', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ device_id: a.device, confirmar: !!confirmar, logica: logica,
                                   bloques: _bloques.map(function (b) { return b.slice(); }) })
        });
        return { status: resp.status, d: await resp.json() };
    }

    window.ptlAprenderTamano = async function () {
        var a = _aprender;
        if (!a || a.fase !== 'tamano') return;
        var campo = document.getElementById('ptl-aprender-n');
        var n = parseInt(campo && campo.value, 10);
        if (!(n >= 1 && n <= ENTRADAS)) { alert('Pon un número de 1 a 16.'); return; }
        // Mismo tamaño: se conservan sus entradas; si no, se recorta o se
        // rellena con las libres en orden. Es solo un relleno hasta aprenderlas.
        var lista = a.original.slice(0, n);
        for (var e = 1; e <= ENTRADAS && lista.length < n; e++) {
            if (lista.indexOf(e) < 0) lista.push(e);
        }
        _bloques[a.bloque] = lista;
        a.n = n;
        a.fase = 'guardando';
        render();
        await guardarTamano(a, false);
    };

    async function guardarTamano(a, confirmar) {
        var r;
        try { r = await guardarAprendido(a, confirmar); } catch (e) { r = null; }
        if (_aprender !== a) return;
        if (r && r.status === 409 && r.d.requiere_confirmacion) {
            a.fase = 'confirmar';
            a.cambios = r.d;
            render();
            return;
        }
        if (!r || !r.d.success) {
            parar('No se pudo guardar el tamaño del bloque: ' + ((r && r.d.message) || 'error de red'));
            return;
        }
        a.guardado = true;
        _ptl.log('Aprender ' + nombre(a.bloque) + ': ' + a.n + ' LEDs');
        _ptl.recargarMapa();
        await empezarLed();
    }

    window.ptlAprenderSeguir = async function () {
        var a = _aprender;
        if (!a || a.fase !== 'confirmar') return;
        a.fase = 'guardando';
        render();
        await guardarTamano(a, true);
    };

    async function empezarLed() {
        var a = _aprender;
        if (!a) return;
        if (a.timer) { clearTimeout(a.timer); a.timer = null; }
        if (a.pos >= a.n) { await ptlAprenderTerminar(); return; }
        var turno = ++a.turno;   // Saltar/Deshacer a mitad de una lectura no deja dos sondeos
        a.fase = 'encendiendo';
        a.candidata = null;
        a.cuenta = 0;
        a.ultimo = null;
        render();
        var d;
        try {
            d = await _ptl.post('/api/pick-to-light/test/entradas',
                                _ptl.payload({ pixel: inicio(a.bloque) + a.pos + 1, color: [0, 120, 0] }));
        } catch (e) { d = null; }
        if (_aprender !== a || a.fase === 'fin' || a.turno !== turno) return;
        var r = bitsDelBloque(d, a.bloque);
        if (r.bits === undefined) { parar(r.error); return; }
        a.ultimo = a.bits = r.bits;
        a.fase = 'esperar';
        render();
        programar(a, turno);
    }

    function programar(a, turno) {
        a.timer = setTimeout(function () { sondear(turno); }, SONDEO_MS);
    }

    async function sondear(turno) {
        var a = _aprender;
        if (!a || a.turno !== turno) return;
        a.timer = null;
        var d;
        try {
            d = await _ptl.post('/api/pick-to-light/test/entradas', _ptl.payload({}));
        } catch (e) { d = null; }
        if (_aprender !== a || a.fase === 'fin' || a.turno !== turno) return;
        var r = bitsDelBloque(d, a.bloque);
        if (r.fatal) { parar(r.error); return; }
        if (r.bits !== undefined && a.ultimo !== null) {
            var cambio = (r.bits ^ a.ultimo) & 0xFFFF;
            var yaTienenLed = aprendidas(a);
            var movidas = [];
            for (var e = 1; e <= ENTRADAS; e++) {
                if ((cambio & (1 << (e - 1))) && yaTienenLed.indexOf(e) < 0) movidas.push(e);
            }
            var antesFase = a.fase, antesCuenta = a.cuenta;
            if (a.fase === 'esperar' && movidas.length) {
                a.candidata = movidas[0];
                a.cuenta = 1;
                a.aviso = movidas.length > 1
                    ? 'Se han movido a la vez ' + movidas.map(function (x) { return 'E' + x; }).join(', ') +
                      '. Me quedo con E' + movidas[0] + '; si no es esa, pulsa «No era esa».'
                    : '';
                a.fase = 'repetir';
            } else if (a.fase === 'repetir' && movidas.length) {
                var otras = movidas.filter(function (x) { return x !== a.candidata; });
                if (otras.length) {
                    a.aviso = 'Se ha movido otra entrada (' + otras.map(function (x) { return 'E' + x; }).join(', ') +
                        ') mientras confirmabas E' + a.candidata + '. Empezamos otra vez este LED: mueve solo su gaveta.';
                    a.fase = 'esperar';
                    a.candidata = null;
                    a.cuenta = 0;
                } else if (++a.cuenta >= MOVIMIENTOS) {
                    a.aviso = '';
                    a.fase = 'logica';
                }
            }
            a.ultimo = r.bits;
            var verAntes = a.bits;
            a.bits = r.bits;
            if (a.fase !== antesFase || a.cuenta !== antesCuenta ||
                (a.fase === 'logica' && verAntes !== r.bits)) render();
        }
        programar(a, turno);
    }

    window.ptlAprenderOtraVez = function () {
        var a = _aprender;
        if (!a || (a.fase !== 'repetir' && a.fase !== 'logica')) return;
        a.fase = 'esperar';
        a.candidata = null;
        a.cuenta = 0;
        a.aviso = '';
        render();
    };

    window.ptlAprenderLogica = function (dentroAhora) {
        var a = _aprender;
        if (!a || a.fase !== 'logica') return;
        var e = a.candidata;
        var ahora = bitDe(a.bits, e);
        var lista = _bloques[a.bloque];
        var donde = lista.indexOf(e);
        if (donde >= 0) lista[donde] = lista[a.pos];   // la tenia de relleno otro LED sin aprender
        lista[a.pos] = e;
        a.aprendido[a.pos] = true;
        a.saltado[a.pos] = false;
        a.logica[e] = dentroAhora ? ahora : 1 - ahora;
        _ptl.log('Aprender ' + nombre(a.bloque) + ': LED ' + (inicio(a.bloque) + a.pos + 1) + ' = E' + e +
                 ' (' + pin(e) + '), dentro lee ' + a.logica[e] + (a.logica[e] ? ' (lógica invertida)' : ''));
        encolarGuardado(a);
        a.pos++;
        empezarLed();
    };

    /** Graba en orden, sin parar el asistente mientras tanto. */
    function encolarGuardado(a) {
        a.cola = a.cola.then(async function () {
            var r;
            try { r = await guardarAprendido(a, true); } catch (e) { r = null; }
            if (!r || !r.d.success) {
                a.errorGuardado = (r && r.d.message) || 'error de red';
                msg('⚠ No se pudo grabar el último LED (' + a.errorGuardado + '). Se reintenta con el siguiente.', false);
            } else {
                a.errorGuardado = null;
            }
        });
    }

    window.ptlAprenderSaltar = function () {
        var a = _aprender;
        if (!a || a.fase === 'tamano' || a.fase === 'confirmar' || a.fase === 'fin') return;
        a.saltado[a.pos] = true;
        _bloques[a.bloque][a.pos] = 0;   // sin sensor: el LED sigue, no se lee
        encolarGuardado(a);
        a.aviso = '';
        a.pos++;
        empezarLed();
    };

    window.ptlAprenderDeshacer = function () {
        var a = _aprender;
        if (!a || a.pos === 0 || a.fase === 'fin') return;
        a.pos--;
        a.aprendido[a.pos] = false;
        a.saltado[a.pos] = false;
        a.aviso = '';
        empezarLed();
    };

    function apagarPlaca(device) {
        if (!device) return;
        fetch('/api/pick-to-light/test/fin', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ device_id: device })
        }).catch(function () {});
    }

    function detener() {
        var a = _aprender;
        if (a && a.timer) clearTimeout(a.timer);
        _aprender = null;
        return a;
    }

    function parar(error) {
        ptlAprenderCancelar();
        msg(error, false);
    }

    window.ptlAprenderTerminar = async function () {
        var a = _aprender;
        if (!a || !a.guardado || a.fase === 'fin') return;
        if (a.timer) { clearTimeout(a.timer); a.timer = null; }
        a.turno++;
        a.fase = 'fin';
        apagarPlaca(a.device);
        a.resumen = 'Grabando…';
        render();
        encolarGuardado(a);   // el último, por si alguno falló por el camino
        await a.cola;
        if (_aprender !== a) return;
        var hechos = a.aprendido.filter(Boolean).length;
        var sinSensor = a.saltado.filter(Boolean).length;
        var faltan = a.n - hechos - sinSensor;
        var invertidas = aprendidas(a).filter(function (e) { return a.logica[e] === 1; });
        a.resumen = (a.errorGuardado
            ? '<span style="color:#f87171;">⚠ No se ha podido grabar: ' + esc(a.errorGuardado) +
              '. Pulsa 💾 Guardar y aplicar para reintentar los bloques.</span><br>'
            : '✅ Grabado en el servidor y enviado a la placa.<br>') +
            nombre(a.bloque) + ': ' + a.n + ' LEDs, ' + hechos + ' aprendidos' +
            (sinSensor ? ', ' + sinSensor + ' sin sensor' : '') +
            (faltan ? ', <b>' + faltan + ' sin aprender</b> (se quedan con la entrada que tenían)' : '') + '.' +
            (invertidas.length ? '<br>Con lógica invertida (dentro lee 1): ' +
                invertidas.map(function (e) { return 'E' + e; }).join(', ') + '.' : '');
        render();
        _ptl.log('Aprender ' + nombre(a.bloque) + ': terminado, ' + hechos + ' de ' + a.n + ' LEDs');
        _ptl.recargarMapa();
    };

    window.ptlAprenderCerrar = function () {
        detener();
        render();
    };

    /** 'sinApagar': quien llama ya manda el test/fin (Apagar todo). */
    window.ptlAprenderCancelar = function (sinApagar) {
        var a = detener();
        if (!a) return;
        if (!sinApagar) apagarPlaca(a.device);
        if (!a.guardado) {
            _bloques[a.bloque] = a.original;   // aún no se había grabado nada
        } else if (a.fase !== 'fin') {
            msg('Has salido del modo aprender. Lo aprendido hasta aquí ya está grabado.', null);
        }
        render();
        _ptl.log('Aprender ' + nombre(a.bloque) + ': salir');
    };

    // Cerrar la pestaña con el modo aprender en marcha dejaria un LED
    // encendido hasta que caduque el modo prueba en la placa.
    window.addEventListener('pagehide', function () {
        if (_aprender && navigator.sendBeacon) {
            try {
                navigator.sendBeacon('/api/pick-to-light/test/fin',
                    new Blob([JSON.stringify({ device_id: _aprender.device })], { type: 'application/json' }));
            } catch (e) { /* nada mas que hacer aqui */ }
        }
    });
})();
