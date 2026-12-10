// ================================
// GESTIÓN DE PUESTOS Y MÁQUINAS
// ================================

let dataPuestos = null;
let dataMaquinas = null;

// Estado PDF modal máquina
let _pdfPendiente = null;          // File object pendiente de subir
let _pdfMaquinaIdActual = null;    // ID de la máquina en edición
let _pdfRegPendiente = null;       // File PDF regulación pendiente de subir

// Cargar datos al iniciar
document.addEventListener('DOMContentLoaded', function() {
    cargarPuestos();
    cargarMaquinas();
    cargarAsignaciones();
});
// ================================
// GESTIÓN DE PUESTOS
// ================================

/**
 * Cargar lista de puestos
 */
async function cargarPuestos() {
    try {
        const response = await fetch('/api/puestos');
        const data = await response.json();
        
        if (data.success) {
            dataPuestos = data.puestos;
            mostrarListaPuestos(data.puestos);
        } else {
            document.getElementById('lista-puestos').innerHTML = '<p class="error">Error al cargar puestos</p>';
        }
    } catch (error) {
        console.error('Error:', error);
        document.getElementById('lista-puestos').innerHTML = '<p class="error">Error de conexión</p>';
    }
}

/**
 * Mostrar lista de puestos
 */
function mostrarListaPuestos(puestos) {
    const container = document.getElementById('lista-puestos');

    if (puestos.length === 0) {
        container.innerHTML = `
            <div class="empty-state">
                <div class="empty-icon">🏢</div>
                <h4>No hay puestos configurados</h4>
                <p>Crea el primer puesto de trabajo para comenzar a organizar tu planta.</p>
                <button class="btn btn-primary" onclick="mostrarModalPuesto()">
                    ➕ Crear Primer Puesto
                </button>
            </div>
        `;
        return;
    }

    container.innerHTML = `
        <div class="puestos-grid">
            ${puestos.map(puesto => {
                const ipBadge = puesto.ip_fija
                    ? `<span class="stat" title="IP fija configurada — identificación automática">🖧 ${puesto.ip_fija}</span>`
                    : `<span class="stat" title="Sin IP fija — usa cookie de navegador" style="opacity:.5">🍪 cookie</span>`;
                return `
                <div class="puesto-card" data-id="${puesto.id}">
                    <div class="puesto-header">
                        <h4>🔧 ${puesto.nombre}</h4>
                        <div class="puesto-actions">
                            <button class="btn-icon" onclick="editarPuesto('${puesto.id}')" title="Editar">✏️</button>
                            <button class="btn-icon" onclick="eliminarPuesto('${puesto.id}')" title="Eliminar">🗑️</button>
                        </div>
                    </div>
                    <p class="puesto-descripcion">${puesto.descripcion || 'Sin descripción'}</p>
                    <div class="puesto-stats">
                        ${chipMaquinas(puesto)}
                        <span class="stat" title="Identificación en pantalla del carro">
                            ${puesto.boton ? `🔘 B${puesto.boton}` : '⚪ sin botón'}
                        </span>
                        ${ipBadge}
                        <span class="stat-status ${puesto.activo ? 'activo' : 'inactivo'}">
                            ${puesto.activo ? '✅ Activo' : '❌ Inactivo'}
                        </span>
                    </div>
                </div>`;
            }).join('')}
        </div>
    `;
}

// ================================
// MÁQUINAS DE UN PUESTO (chip + modal)
// ================================

let _puestoMaquinasId = null;   // puesto abierto en el modal

/** Recarga puestos y máquinas (chips) y repinta los modales abiertos. */
async function refrescarChips() {
    await Promise.all([cargarPuestos(), cargarMaquinas()]);
    if (document.getElementById('modal-terminales-maquina').classList.contains('active')) pintarTerminalesMaquina();
    if (document.getElementById('modal-maquinas-puesto').classList.contains('active')) pintarMaquinasPuesto();
}

/** Chip clicable con el nº de máquinas del puesto. */
function chipMaquinas(puesto) {
    const n = puesto.maquinas ? puesto.maquinas.length : 0;
    return `<button type="button" class="chip-terminales ${n ? '' : 'vacio'}"
                onclick="event.stopPropagation();abrirMaquinasPuesto('${puesto.id}')"
                title="${n ? 'Ver las máquinas de este puesto' : 'Sin máquinas — clic para añadir'}">⚙️ ${n} máq.</button>`;
}

function abrirMaquinasPuesto(puestoId) {
    _puestoMaquinasId = puestoId;
    pintarMaquinasPuesto();
    document.getElementById('modal-maquinas-puesto').classList.add('active');
}

function pintarMaquinasPuesto() {
    const puesto = (dataPuestos || []).find(p => p.id === _puestoMaquinasId);
    if (!puesto) { cerrarModal('modal-maquinas-puesto'); return; }
    const maquinas = puesto.maquinas || [];
    document.getElementById('modal-maquinas-titulo').textContent = `Máquinas de ${puesto.nombre}`;
    document.getElementById('modal-maquinas-sub').textContent =
        `${maquinas.length} máquina${maquinas.length !== 1 ? 's' : ''}`;
    const cont = document.getElementById('modal-maquinas-lista');
    cont.innerHTML = maquinas.length ? maquinas.map(m => {
        const tipo = m.tipo_operacion || 'MANUAL';
        const cls = tipo === 'AUTOMATICA' ? 'automatica' : tipo === 'SEMI-AUTOMATICA' ? 'semi' : 'manual';
        const icon = tipo === 'AUTOMATICA' ? '🤖' : tipo === 'SEMI-AUTOMATICA' ? '⚡' : '🤚';
        const n = (m.terminales_asignados || []).length;
        return `
        <div class="mt-row mt-row-maq">
            <div class="mt-info">
                <span class="mt-code">${m.nombre}</span>
                <span class="mt-sub">${m.modelo || 'Sin modelo'} · <span class="badge-tipo ${cls}" style="font-size:0.62rem;padding:1px 6px;">${icon} ${tipo}</span></span>
            </div>
            <div class="mt-acciones">
                <button type="button" class="chip-terminales ${n ? '' : 'vacio'}" title="Ver los terminales de esta máquina"
                        onclick="abrirTerminalesMaquina('${m.id}')">🔗 ${n} terminal${n !== 1 ? 'es' : ''}</button>
                <button type="button" class="btn-icon" title="Ir a la máquina" onclick="irAMaquina('${m.id}')">➡️</button>
                <button type="button" class="btn-icon" title="Editar" onclick="cerrarModal('modal-maquinas-puesto');editarMaquina('${m.id}')">✏️</button>
            </div>
        </div>`;
    }).join('') : '<div class="mt-vacio">Este puesto todavía no tiene máquinas.</div>';
}

/** Cierra el modal y salta a la tarjeta de la máquina en la sección Máquinas. */
function irAMaquina(maquinaId) {
    cerrarModal('modal-maquinas-puesto');
    gpNav('maquinas');
    const card = document.querySelector(`.maquina-card[data-id="${maquinaId}"]`);
    if (card) {
        card.scrollIntoView({ behavior: 'smooth', block: 'center' });
        card.classList.add('resaltada');
        setTimeout(() => card.classList.remove('resaltada'), 2200);
    }
}

/** Añade una máquina con el puesto ya elegido. */
function anadirMaquinaAPuesto() {
    const puestoId = _puestoMaquinasId;
    cerrarModal('modal-maquinas-puesto');
    mostrarModalMaquina();
    document.getElementById('maquina-puesto').value = puestoId || '';
}

/**
 * Mostrar modal para crear/editar puesto
 */
function mostrarModalPuesto(puestoId = null) {
    const modal = document.getElementById('modal-puesto');
    const titulo = modal.querySelector('h3');
    
    // Marcar en el desplegable qué botones están ya cogidos por otros puestos
    const selBoton = document.getElementById('puesto-boton');
    if (selBoton) {
        const propio = puestoId ? dataPuestos.find(p => p.id === puestoId) : null;
        selBoton.innerHTML = '<option value="">— Sin botón —</option>';
        for (let n = 1; n <= 7; n++) {
            const duenyo = dataPuestos.find(p => p.boton === n && p.id !== puestoId);
            selBoton.innerHTML += `<option value="${n}" ${duenyo ? 'disabled' : ''}>`
                + `Botón ${n}${duenyo ? ` (ocupado por ${duenyo.nombre})` : ''}</option>`;
        }
        selBoton.value = propio && propio.boton ? String(propio.boton) : '';
    }

    if (puestoId) {
        titulo.textContent = 'Editar Puesto';
        const puesto = dataPuestos.find(p => p.id === puestoId);
        if (puesto) {
            document.getElementById('puesto-nombre').value = puesto.nombre;
            document.getElementById('puesto-descripcion').value = puesto.descripcion || '';
            document.getElementById('puesto-ip').value = puesto.ip_fija || '';
        }
    } else {
        titulo.textContent = 'Nuevo Puesto';
        document.getElementById('puesto-nombre').value = '';
        document.getElementById('puesto-descripcion').value = '';
        document.getElementById('puesto-ip').value = '';
    }
    
    modal.dataset.editId = puestoId || '';
    modal.classList.add('active');
}

/**
 * Guardar puesto
 */
async function guardarPuesto() {
    const nombre      = document.getElementById('puesto-nombre').value.trim();
    const descripcion = document.getElementById('puesto-descripcion').value.trim();
    const boton       = document.getElementById('puesto-boton')?.value || '';
    const ip_fija     = document.getElementById('puesto-ip')?.value.trim() || '';
    const editId      = document.getElementById('modal-puesto').dataset.editId;

    if (!nombre) {
        alert('El nombre del puesto es obligatorio');
        return;
    }

    try {
        const url    = editId ? `/api/puestos/${editId}` : '/api/puestos';
        const method = editId ? 'PUT' : 'POST';

        const response = await fetch(url, {
            method,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                nombre,
                descripcion,
                boton:    boton === '' ? null : parseInt(boton, 10),
                ip_fija:  ip_fija || '',
            })
        });

        const data = await response.json();

        if (data.success) {
            cerrarModal('modal-puesto');
            cargarPuestos();
            mostrarNotificacion(editId ? 'Puesto actualizado correctamente' : 'Puesto creado correctamente', 'success');
        } else {
            alert('Error: ' + data.message);
        }
    } catch (error) {
        console.error('Error:', error);
        alert('Error al guardar el puesto');
    }
}

/**
 * Editar puesto
 */
function editarPuesto(puestoId) {
    mostrarModalPuesto(puestoId);
}

/**
 * Eliminar puesto
 */
async function eliminarPuesto(puestoId) {
    const puesto = dataPuestos.find(p => p.id === puestoId);
    const nombrePuesto = puesto ? puesto.nombre : 'este puesto';
    
    if (!confirm(`¿Estás seguro de que quieres eliminar "${nombrePuesto}"?\n\nEsta acción eliminará también todas las máquinas asignadas y no se puede deshacer.`)) {
        return;
    }
    
    try {
        const response = await fetch(`/api/puestos/${puestoId}`, {
            method: 'DELETE'
        });
        
        const data = await response.json();
        
        if (data.success) {
            cargarPuestos();
            mostrarNotificacion('Puesto eliminado correctamente', 'success');
        } else {
            alert('Error: ' + data.message);
        }
    } catch (error) {
        console.error('Error:', error);
        alert('Error al eliminar el puesto');
    }
}

// ================================
// GESTIÓN DE MÁQUINAS
// ================================

/**
 * Cargar lista de máquinas
 */
async function cargarMaquinas() {
    try {
        // Cargar puestos primero para el selector
        if (!dataPuestos) {
            await cargarPuestos();
        }
        
        const response = await fetch('/api/maquinas');
        const data = await response.json();
        
        if (data.success) {
            dataMaquinas = data.maquinas;
            mostrarListaMaquinas(data.maquinas);
            actualizarSelectorPuestos();
        } else {
            document.getElementById('lista-maquinas').innerHTML = '<p class="error">Error al cargar máquinas</p>';
        }
    } catch (error) {
        console.error('Error:', error);
        document.getElementById('lista-maquinas').innerHTML = '<p class="error">Error de conexión</p>';
    }
}

/**
 * Mostrar lista de máquinas
 */
function mostrarListaMaquinas(maquinas) {
    const container = document.getElementById('lista-maquinas');
    const busqueda = _textoBusquedaMaquina();

    if (busqueda && maquinas.length) {
        maquinas = maquinas.filter(m => _maquinaCoincide(m, busqueda));
        if (!maquinas.length) {
            container.innerHTML = `<div class="empty-state"><div class="empty-icon">🔍</div>
                <h4>Ninguna máquina coincide con la búsqueda</h4>
                <p>Prueba con menos cifras de la matrícula, o con parte del nombre.</p></div>`;
            return;
        }
    }

    if (maquinas.length === 0) {
        container.innerHTML = `
            <div class="empty-state">
                <div class="empty-icon">⚙️</div>
                <h4>No hay máquinas configuradas</h4>
                <p>Agrega máquinas a los puestos de trabajo para comenzar la asignación de terminales.</p>
                <button class="btn btn-primary" onclick="mostrarModalMaquina()">
                    ➕ Crear Primera Máquina
                </button>
            </div>
        `;
        return;
    }
    
    // Agrupar máquinas por puesto
    const maquinasPorPuesto = {};
    maquinas.forEach(maquina => {
        const puestoNombre = maquina.puesto_nombre || 'Sin asignar';
        if (!maquinasPorPuesto[puestoNombre]) {
            maquinasPorPuesto[puestoNombre] = [];
        }
        maquinasPorPuesto[puestoNombre].push(maquina);
    });
    
    container.innerHTML = Object.entries(maquinasPorPuesto).map(([puestoNombre, maquinasPuesto]) => `
        <div class="puesto-grupo">
            <h4 class="puesto-titulo">🏢 ${puestoNombre}</h4>
            <div class="maquinas-grid">
                ${maquinasPuesto.map(maquina => {
                    const tipo = maquina.tipo_operacion || 'MANUAL';
                    const tipoCls = tipo === 'AUTOMATICA' ? 'automatica' : tipo === 'SEMI-AUTOMATICA' ? 'semi' : 'manual';
                    const tipoIcon = tipo === 'AUTOMATICA' ? '🤖' : tipo === 'SEMI-AUTOMATICA' ? '⚡' : '🤚';
                    const regBadge = maquina.lleva_regulacion
                        ? `<span class="badge-reg">🔧 REG</span>` : '';
                    const pdfBtn = maquina.pdf_instrucciones
                        ? `<button class="btn-pdf" onclick="event.stopPropagation();verPdfMaquina('${maquina.id}')" title="Ver PDF">📄 PDF</button>`
                        : `<button class="btn-pdf sin-pdf" onclick="event.stopPropagation();editarMaquina('${maquina.id}')" title="Adjuntar PDF">📄 PDF</button>`;
                    return `
                    <div class="maquina-card tipo-${tipoCls}" data-id="${maquina.id}">
                        <div class="maquina-header">
                            <h5>${maquina.nombre}</h5>
                            <div class="maquina-actions">
                                <button class="btn-icon" onclick="editarMaquina('${maquina.id}')" title="Editar">✏️</button>
                                <button class="btn-icon" onclick="eliminarMaquina('${maquina.id}')" title="Eliminar">🗑️</button>
                            </div>
                        </div>
                        <p class="maquina-modelo">${maquina.modelo || 'Sin modelo'}</p>
                        <p class="maquina-modelo">${maquina.matricula ? '🏷️ ' + maquina.matricula : 'Sin matrícula'}${maquina.tag_uid ? ' · 📡' : ''}</p>
                        ${maquina.calibracion_envio_id ? lineaCalibracion(maquina) : lineaInspeccion(maquina.inspeccion_valida_hasta)}
                        ${botonCalibracion(maquina)}
                        <p class="maquina-descripcion">${maquina.descripcion || 'Sin descripción'}</p>
                        <div class="maquina-stats" style="gap:6px;flex-wrap:wrap;">
                            <span class="badge-tipo ${tipoCls}">${tipoIcon} ${tipo}</span>
                            ${regBadge}
                            ${pdfBtn}
                            ${chipTerminales(maquina)}
                            <span class="stat-status ${maquina.activo ? 'activo' : 'inactivo'}">
                                ${maquina.activo ? '✅ Activa' : '❌ Inactiva'}
                            </span>
                        </div>
                    </div>`;
                }).join('')}
            </div>
        </div>
    `).join('');
}

// ================================
// TERMINALES DE UNA MÁQUINA (chip + modal)
// ================================

let _maquinaTerminalesId = null;     // máquina abierta en el modal
let _maquinaDestinoPendiente = null; // se preselecciona al pintar Terminales

/** Chip clicable con la cantidad de terminales asignados a la máquina. */
function chipTerminales(maquina) {
    const n = maquina.terminales_asignados ? maquina.terminales_asignados.length : 0;
    const titulo = n ? 'Ver los terminales asignados' : 'Sin terminales — clic para asignar';
    return `<button type="button" class="chip-terminales ${n ? '' : 'vacio'}"
                onclick="event.stopPropagation();abrirTerminalesMaquina('${maquina.id}')"
                title="${titulo}">🔗 ${n} terminal${n !== 1 ? 'es' : ''}</button>`;
}

/** Abre el modal con los terminales de la máquina (quitar / asignar más). */
function abrirTerminalesMaquina(maquinaId) {
    _maquinaTerminalesId = maquinaId;
    pintarTerminalesMaquina();
    document.getElementById('modal-terminales-maquina').classList.add('active');
}

function pintarTerminalesMaquina() {
    const maquina = (dataMaquinas || []).find(m => m.id === _maquinaTerminalesId);
    if (!maquina) { cerrarModal('modal-terminales-maquina'); return; }
    const lista = maquina.terminales_asignados || [];
    document.getElementById('modal-terminales-titulo').textContent =
        `Terminales de ${maquina.nombre}`;
    document.getElementById('modal-terminales-sub').textContent =
        `${maquina.puesto_nombre || 'Sin puesto'} · ${lista.length} terminal${lista.length !== 1 ? 'es' : ''}`;
    const cont = document.getElementById('modal-terminales-lista');
    cont.innerHTML = lista.length
        ? lista.map(t => `
            <div class="mt-row">
                <span class="mt-code">${t}</span>
                <button type="button" class="btn-desvincular" title="Quitar de esta máquina"
                        onclick="quitarTerminalDeMaquina('${t}')">✕</button>
            </div>`).join('')
        : '<div class="mt-vacio">Esta máquina no tiene terminales asignados.</div>';
}

async function quitarTerminalDeMaquina(terminal) {
    try {
        const resp = await fetch('/api/desasignar-terminal', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ terminal })
        });
        const data = await resp.json();
        if (!data.success) { alert('Error: ' + data.message); return; }
        await refrescarChips();          // chips y dataMaquinas/dataPuestos
        cargarAsignaciones();            // la pestaña Terminales también cambia
    } catch (e) {
        console.error(e);
        alert('Error al quitar el terminal');
    }
}

/** Lleva a Terminales con «Solo sin asignar» y esta máquina como destino. */
function asignarMasAMaquina() {
    _maquinaDestinoPendiente = _maquinaTerminalesId;
    document.getElementById('filtro-estado').value = 'sin-asignar';
    cerrarModal('modal-terminales-maquina');
    gpNav('terminales');   // recarga las asignaciones y aplica la preselección
}

/**
 * Actualizar selector de puestos en el modal
 */
function actualizarSelectorPuestos() {
    const selector = document.getElementById('maquina-puesto');
    selector.innerHTML = '<option value="">Selecciona un puesto...</option>';
    
    if (dataPuestos && dataPuestos.length > 0) {
        dataPuestos.forEach(puesto => {
            if (puesto.activo) {
                selector.innerHTML += `<option value="${puesto.id}">${puesto.nombre}</option>`;
            }
        });
    }
}

/**
 * Mostrar modal para crear/editar máquina
 */
/*
 * Matrícula: el prefijo de las herramientas (el mismo que en la sustituta) va
 * fijo delante y solo se escribe el número. Si lo escrito empieza por letra es
 * una matrícula entera de otro formato: se guarda tal cual y el prefijo se oculta.
 */
function _prefijoMatricula() {
    return document.getElementById('maquina-matricula').dataset.prefijo || '';
}

function _matriculaEsEntera(valor) {
    return /^[A-Za-zÑñ]/.test(valor);
}

function _refrescarPrefijoMatricula() {
    const valor = document.getElementById('maquina-matricula').value.trim();
    document.getElementById('maquina-matricula-prefijo').style.display =
        _matriculaEsEntera(valor) ? 'none' : '';
}

function _ponerMatricula(matricula) {
    const prefijo = _prefijoMatricula();
    let valor = (matricula || '').trim();
    if (prefijo && valor.toUpperCase().startsWith(prefijo.toUpperCase())) {
        valor = valor.slice(prefijo.length);
    }
    document.getElementById('maquina-matricula').value = valor;
    _refrescarPrefijoMatricula();
}

function _leerMatricula() {
    const valor = document.getElementById('maquina-matricula').value.trim();
    if (!valor || _matriculaEsEntera(valor)) return valor;
    return _prefijoMatricula() + valor;
}

document.addEventListener('DOMContentLoaded', () => {
    const campo = document.getElementById('maquina-matricula');
    if (campo) campo.addEventListener('input', _refrescarPrefijoMatricula);
});

function mostrarModalMaquina(maquinaId = null) {
    const modal = document.getElementById('modal-maquina');
    const titulo = modal.querySelector('h3');
    
    console.log('Abriendo modal para máquina:', maquinaId);
    console.log('Datos de máquinas disponibles:', dataMaquinas);
    
    // Actualizar selector de puestos
    actualizarSelectorPuestos();

    const maquinaRfid = maquinaId && dataMaquinas ? dataMaquinas.find(m => m.id === maquinaId) : null;
    _ponerMatricula(maquinaRfid ? maquinaRfid.matricula : '');
    document.getElementById('maquina-inspeccion').value = maquinaRfid ? (maquinaRfid.inspeccion_valida_hasta || '') : '';
    _pintarRfidMaquina(maquinaRfid);

    if (maquinaId) {
        titulo.textContent = 'Editar Máquina';
        const maquina = dataMaquinas ? dataMaquinas.find(m => m.id === maquinaId) : null;
        console.log('Máquina encontrada para edición:', maquina);
        
        if (maquina) {
            // Esperar un poco para que el selector se actualice
            setTimeout(() => {
                document.getElementById('maquina-puesto').value = maquina.puesto_id || '';
                document.getElementById('maquina-nombre').value = maquina.nombre || '';
                document.getElementById('maquina-modelo').value = maquina.modelo || '';
                document.getElementById('maquina-descripcion').value = maquina.descripcion || '';

                // Tipo de operación
                const tipo = maquina.tipo_operacion || 'MANUAL';
                const radioEl = document.querySelector(`input[name="maquina-tipo"][value="${tipo}"]`);
                if (radioEl) radioEl.checked = true;

                // PDF existente
                _pdfPendiente = null;
                _pdfMaquinaIdActual = maquina.id;
                if (maquina.pdf_instrucciones) {
                    document.getElementById('pdf-drop-area').style.display = 'none';
                    document.getElementById('pdf-existente-nombre').textContent = maquina.pdf_instrucciones;
                    document.getElementById('pdf-existente-bar').style.display = 'flex';
                    document.getElementById('pdf-info-bar').style.display = 'none';
                } else {
                    document.getElementById('pdf-drop-area').style.display = '';
                    document.getElementById('pdf-existente-bar').style.display = 'none';
                    document.getElementById('pdf-info-bar').style.display = 'none';
                    document.getElementById('pdf-drop-area').classList.remove('tiene-pdf');
                    document.getElementById('pdf-drop-area').textContent = '📄 Clic para adjuntar PDF de instrucciones';
                }

                // Regulación
                const llevaReg = !!maquina.lleva_regulacion;
                document.getElementById('maquina-lleva-regulacion').checked = llevaReg;
                document.getElementById('pdf-reg-group').style.display = llevaReg ? '' : 'none';
                _pdfRegPendiente = null;
                if (llevaReg && maquina.pdf_regulacion) {
                    document.getElementById('pdf-reg-drop-area').style.display = 'none';
                    document.getElementById('pdf-reg-existente-nombre').textContent = maquina.pdf_regulacion;
                    document.getElementById('pdf-reg-existente-bar').style.display = 'flex';
                    document.getElementById('pdf-reg-info-bar').style.display = 'none';
                } else {
                    document.getElementById('pdf-reg-drop-area').style.display = '';
                    document.getElementById('pdf-reg-existente-bar').style.display = 'none';
                    document.getElementById('pdf-reg-info-bar').style.display = 'none';
                    document.getElementById('pdf-reg-drop-area').textContent = '🔧 Clic para adjuntar PDF de regulación';
                }
            }, 100);
        } else {
            console.error('Máquina no encontrada con ID:', maquinaId);
        }
    } else {
        titulo.textContent = 'Nueva Máquina';
        document.getElementById('maquina-puesto').value = '';
        document.getElementById('maquina-nombre').value = '';
        document.getElementById('maquina-modelo').value = '';
        document.getElementById('maquina-descripcion').value = '';
        // Reset tipo
        const radioManual = document.querySelector('input[name="maquina-tipo"][value="MANUAL"]');
        if (radioManual) radioManual.checked = true;
        // Reset PDF
        _pdfPendiente = null;
        _pdfMaquinaIdActual = null;
        document.getElementById('pdf-drop-area').style.display = '';
        document.getElementById('pdf-drop-area').classList.remove('tiene-pdf');
        document.getElementById('pdf-drop-area').textContent = '📄 Clic para adjuntar PDF de instrucciones';
        document.getElementById('pdf-info-bar').style.display = 'none';
        document.getElementById('pdf-existente-bar').style.display = 'none';
        // Reset regulación
        document.getElementById('maquina-lleva-regulacion').checked = false;
        document.getElementById('pdf-reg-group').style.display = 'none';
        _pdfRegPendiente = null;
        document.getElementById('pdf-reg-drop-area').style.display = '';
        document.getElementById('pdf-reg-drop-area').textContent = '🔧 Clic para adjuntar PDF de regulación';
        document.getElementById('pdf-reg-info-bar').style.display = 'none';
        document.getElementById('pdf-reg-existente-bar').style.display = 'none';
    }
    
    modal.dataset.editId = maquinaId || '';
    modal.classList.add('active');
}

const INSPECCION_MESES_AVISO = 2;   // el mismo que MESES_AVISO en app/inspeccion.py

const MESES_TEXTO = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio',
                     'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'];

/** Línea de la tarjeta con la validez de la inspección: vale el mes entero (AAAA-MM). */
function lineaInspeccion(hasta) {
    if (!hasta) return '<p class="maquina-modelo">Inspección sin anotar</p>';
    const [anio, mes] = hasta.split('-').map(Number);
    const fin = new Date(anio, mes, 0);   // último día de ese mes
    const ahora = new Date();
    const hoy = new Date(ahora.getFullYear(), ahora.getMonth(), ahora.getDate());
    // Meses que quedan, contando el actual: con enero en la etiqueta, en diciembre quedan 2.
    const quedan = (anio - hoy.getFullYear()) * 12 + mes - (hoy.getMonth() + 1) + 1;
    const texto = `${MESES_TEXTO[mes - 1]} de ${anio}`;
    if (fin < hoy) return `<p class="maquina-modelo" style="color:#f87171;font-weight:600;">⛔ Inspección caducada (valía hasta ${texto}): bloqueada</p>`;
    if (quedan <= INSPECCION_MESES_AVISO) return `<p class="maquina-modelo" style="color:#fbbf24;font-weight:600;">⚠️ Inspección vence a final de ${texto}</p>`;
    return `<p class="maquina-modelo">🗓️ Inspección hasta ${texto}</p>`;
}


/** En calibración (app/calibracion.py): se vuelve a casa desde engastado, pasándola por un lector. */
function lineaCalibracion(maquina) {
    const s = maquina.calibracion_sustituta;
    return s
        ? `<p class="maquina-modelo" style="color:#60a5fa;font-weight:600;">🧪 En calibración · se usa la sustituta ${s}</p>`
        : `<p class="maquina-modelo" style="color:#f87171;font-weight:600;">🧪 En calibración, sin sustituta: bloqueada</p>`;
}


// ── Buscador de Máquinas: por matrícula (sin espacios ni mayúsculas, vale con
// solo el número) o por nombre. Calidad pide las herramientas por matrícula.
function _normalizarBusqueda(texto) {
    return String(texto || '').toUpperCase().replace(/\s+/g, '');
}

function _textoBusquedaMaquina() {
    const campo = document.getElementById('buscar-maquina');
    return campo ? _normalizarBusqueda(campo.value) : '';
}

function _maquinaCoincide(maquina, busqueda) {
    return _normalizarBusqueda(maquina.matricula).includes(busqueda)
        || _normalizarBusqueda(maquina.nombre).includes(busqueda);
}

function filtrarMaquinas() {
    if (dataMaquinas) mostrarListaMaquinas(dataMaquinas);
}


// ── Enviar a calibración desde Admin (lo mismo que el botón del aviso de
// inspección en engastado, ver app/calibracion.py). Devolver la original sigue
// siendo en engastado, pasándola por el lector.
let _calibracionMaquinaId = null;

function botonCalibracion(maquina) {
    const texto = !maquina.calibracion_envio_id ? '🧪 Enviada a calibración'
        : maquina.calibracion_sustituta ? '🔁 Cambiar sustituta' : '🔁 Anotar sustituta';
    return `<button type="button" class="btn btn-secondary btn-sm" style="margin:4px 0;font-size:.78rem;padding:4px 10px;"
                onclick="event.stopPropagation();calibracionDesdeAdmin('${maquina.id}')">${texto}</button>`;
}

async function _postCalibracionAdmin(maquinaId, accion, cuerpo) {
    try {
        const r = await fetch(`/api/maquinas/${encodeURIComponent(maquinaId)}/calibracion/${accion}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ desde: 'admin', ...(cuerpo || {}) })
        });
        return await r.json();
    } catch (e) {
        return { success: false, motivo: 'No hay conexión con el servidor', consejo: 'Vuelve a intentarlo' };
    }
}

function _textoRechazo(d) {
    return [d.motivo || d.message || 'No se ha podido guardar', d.consejo].filter(Boolean).join('. ');
}

async function calibracionDesdeAdmin(maquinaId) {
    const maquina = (dataMaquinas || []).find(m => m.id === maquinaId);
    if (!maquina) return;
    const nombre = maquina.matricula ? `${maquina.nombre} (${maquina.matricula})` : maquina.nombre;
    if (!maquina.calibracion_envio_id) {
        if (!confirm(`¿Marcar ${nombre} como enviada a calibración?\n\n` +
                     'Sin sustituta quedará bloqueada en engastado hasta que vuelva.')) return;
        const d = await _postCalibracionAdmin(maquinaId, 'enviar');
        if (!d || !d.success) { alert(_textoRechazo(d || {})); return; }
        await refrescarChips();
    }
    _calibracionMaquinaId = maquinaId;
    document.getElementById('cal-admin-maquina').textContent = `🔧 ${nombre} · en calibración`;
    document.getElementById('cal-admin-numero').value = '';
    document.getElementById('cal-admin-mes').value = '';
    document.getElementById('cal-admin-aviso').style.display = 'none';
    document.getElementById('modal-calibracion').classList.add('active');
    setTimeout(() => document.getElementById('cal-admin-numero').focus(), 50);
}

async function guardarSustitutaAdmin() {
    const boton = document.getElementById('cal-admin-guardar');
    const aviso = document.getElementById('cal-admin-aviso');
    boton.disabled = true;
    const d = await _postCalibracionAdmin(_calibracionMaquinaId, 'sustituta', {
        numero: document.getElementById('cal-admin-numero').value,
        valida_hasta: document.getElementById('cal-admin-mes').value
    });
    boton.disabled = false;
    if (!d || !d.success) {
        aviso.textContent = _textoRechazo(d || {});
        aviso.style.display = 'block';
        return;
    }
    cerrarModal('modal-calibracion');
    await refrescarChips();
}

document.addEventListener('DOMContentLoaded', () => {
    const numero = document.getElementById('cal-admin-numero');
    if (numero) numero.addEventListener('input', () => { numero.value = numero.value.replace(/\D/g, ''); });
});


// ── Etiqueta RFID de la máquina: mismo lector y misma captura que las tarjetas
// de operario, ver app/routes/maquinas_rfid.py.
let _maqCaptura = null;

function _maqRfidBoton(texto, alPulsar) {
    const boton = document.createElement('button');
    boton.type = 'button';
    boton.className = 'btn btn-secondary';
    boton.textContent = texto;
    boton.onclick = alPulsar;
    return boton;
}

function _maqRfidTexto(texto, color) {
    const span = document.createElement('span');
    span.textContent = texto;
    if (color) span.style.color = color;
    return span;
}

function _pararCapturaMaquina(cancelarServidor) {
    const anterior = _maqCaptura;
    _maqCaptura = null;
    if (anterior) clearTimeout(anterior.timer);
    if (cancelarServidor && anterior) {
        fetch(`/api/maquinas/${anterior.id}/rfid/captura/${anterior.token}`, { method: 'DELETE' }).catch(() => {});
    }
}

function _pintarRfidMaquina(maquina, aviso, colorAviso) {
    _pararCapturaMaquina(true);
    const cont = document.getElementById('maquina-rfid');
    cont.innerHTML = '';
    if (!maquina) {
        cont.appendChild(_maqRfidTexto('Guarda la máquina para poder asignarle la etiqueta.', 'var(--text-muted)'));
        return;
    }
    cont.appendChild(_maqRfidTexto(maquina.tag_uid ? `📡 ${maquina.tag_uid}` : 'Sin etiqueta'));
    cont.appendChild(_maqRfidBoton(maquina.tag_uid ? 'Cambiar' : 'Asignar etiqueta', () => _elegirLectorMaquina(maquina)));
    if (maquina.tag_uid) cont.appendChild(_maqRfidBoton('Quitar', () => _quitarRfidMaquina(maquina)));
    if (aviso) cont.appendChild(_maqRfidTexto(aviso, colorAviso));
}

async function _elegirLectorMaquina(maquina) {
    const cont = document.getElementById('maquina-rfid');
    cont.innerHTML = '';
    cont.appendChild(_maqRfidTexto('Buscando lectores conectados...'));
    try {
        const resp = await fetch('/api/esp32/rfid/devices');
        const data = await resp.json();
        if (!resp.ok || !data.success) throw new Error(data.error || 'No se pudieron cargar los lectores');
        const conectados = (data.devices || []).filter(d => d.online);
        const lectores = conectados.filter(d => d.fw === data.firmware_version);
        if (!lectores.length) {
            _pintarRfidMaquina(maquina, conectados.length
                ? 'Los lectores conectados necesitan actualizarse antes de registrar etiquetas.'
                : 'No hay lectores RFID conectados.', '#f87171');
            return;
        }
        const selector = document.createElement('select');
        lectores.forEach(lector => {
            const opcion = document.createElement('option');
            opcion.value = lector.id;
            opcion.textContent = `${lector.nombre || lector.id}${lector.puesto_nombre ? ' · ' + lector.puesto_nombre : ''}`;
            selector.appendChild(opcion);
        });
        selector.style.maxWidth = '240px';
        cont.innerHTML = '';
        cont.appendChild(selector);
        cont.appendChild(_maqRfidBoton('Preparar lector', () => _armarCapturaMaquina(maquina, selector.value)));
        cont.appendChild(_maqRfidBoton('Cancelar', () => _pintarRfidMaquina(maquina)));
    } catch (error) {
        _pintarRfidMaquina(maquina, error.message, '#f87171');
    }
}

async function _armarCapturaMaquina(maquina, deviceId) {
    try {
        const resp = await fetch(`/api/maquinas/${maquina.id}/rfid/captura`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ device_id: deviceId })
        });
        const data = await resp.json();
        if (!resp.ok || !data.success) throw new Error(data.error || 'No se pudo preparar el lector');
        _maqCaptura = { id: maquina.id, token: data.token, vence: Date.now() + data.segundos * 1000, timer: null };
        _sondearCapturaMaquina(maquina, _maqCaptura);
    } catch (error) {
        _pintarRfidMaquina(maquina, error.message, '#f87171');
    }
}

async function _sondearCapturaMaquina(maquina, captura) {
    if (_maqCaptura !== captura) return;
    // Cerrar el modal no puede dejar el lector esperando una etiqueta: la
    // siguiente tarjeta de operario se tomaría por la de esta máquina.
    if (!document.getElementById('modal-maquina').classList.contains('active')) {
        _pararCapturaMaquina(true);
        return;
    }
    try {
        const resp = await fetch(`/api/maquinas/${captura.id}/rfid/captura/${captura.token}`);
        const data = await resp.json();
        if (_maqCaptura !== captura) return;
        if (resp.ok && data.success && data.estado !== 'armada') {
            _maqCaptura = null;
            const asignada = data.estado === 'asignada';
            if (asignada) {
                maquina.tag_uid = data.uid;
                refrescarChips();
            }
            _pintarRfidMaquina(maquina, data.mensaje, asignada ? '#4ade80' : '#f87171');
            return;
        }
    } catch (e) { /* Un corte breve no cancela la captura; se vuelve a consultar. */ }
    if (Date.now() >= captura.vence) {
        _maqCaptura = null;
        _pintarRfidMaquina(maquina, 'Se agotó el tiempo. Vuelve a intentarlo.', '#f87171');
        return;
    }
    const cont = document.getElementById('maquina-rfid');
    cont.innerHTML = '';
    cont.appendChild(_maqRfidTexto(`Lector preparado. Pasa la etiqueta (${Math.ceil((captura.vence - Date.now()) / 1000)} s)`, '#60a5fa'));
    cont.appendChild(_maqRfidBoton('Cancelar', () => _pintarRfidMaquina(maquina, 'Captura cancelada.')));
    captura.timer = setTimeout(() => _sondearCapturaMaquina(maquina, captura), 1000);
}

async function _quitarRfidMaquina(maquina) {
    if (!confirm('¿Quitar la etiqueta RFID de esta máquina?')) return;
    try {
        const resp = await fetch(`/api/maquinas/${maquina.id}/rfid`, { method: 'DELETE' });
        const data = await resp.json();
        if (!resp.ok || !data.success) throw new Error(data.error || 'No se pudo quitar la etiqueta');
        maquina.tag_uid = null;
        refrescarChips();
        _pintarRfidMaquina(maquina, 'Etiqueta quitada.');
    } catch (error) {
        _pintarRfidMaquina(maquina, error.message, '#f87171');
    }
}

/**
 * Guardar máquina
 */
async function guardarMaquina() {
    const puestoId = document.getElementById('maquina-puesto').value;
    const nombre = document.getElementById('maquina-nombre').value.trim();
    const modelo = document.getElementById('maquina-modelo').value.trim();
    const matricula = _leerMatricula();
    const inspeccion = document.getElementById('maquina-inspeccion').value;
    const descripcion = document.getElementById('maquina-descripcion').value.trim();
    const editId = document.getElementById('modal-maquina').dataset.editId;
    const tipoRadio = document.querySelector('input[name="maquina-tipo"]:checked');
    const tipoOperacion = tipoRadio ? tipoRadio.value : 'MANUAL';
    const llevaRegulacion = document.getElementById('maquina-lleva-regulacion').checked;
    
    if (!puestoId) {
        alert('Debe seleccionar un puesto de trabajo');
        return;
    }
    
    if (!nombre) {
        alert('El nombre de la máquina es obligatorio');
        return;
    }
    
    try {
        const url = editId ? `/api/maquinas/${editId}` : '/api/maquinas';
        const method = editId ? 'PUT' : 'POST';
        
        const response = await fetch(url, {
            method: method,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                puesto_id: puestoId,
                nombre: nombre,
                modelo: modelo || '',
                matricula: matricula,
                inspeccion_valida_hasta: inspeccion,
                descripcion: descripcion || '',
                tipo_operacion: tipoOperacion,
                lleva_regulacion: llevaRegulacion
            })
        });

        // Una matrícula repetida llega como 409 con su motivo: hay que enseñarlo.
        const data = await response.json().catch(() => ({}));

        if (!response.ok || !data.success) {
            alert('Error del servidor: ' + (data.message || data.error || `HTTP ${response.status}`));
            return;
        }

        const maquinaId = editId || data.maquina.id;

        // Subir PDF pendiente si lo hay
        if (_pdfPendiente) {
            const formData = new FormData();
            formData.append('pdf', _pdfPendiente);
            const pdfResp = await fetch(`/api/maquinas/${maquinaId}/pdf`, {
                method: 'POST',
                body: formData
            });
            const pdfData = await pdfResp.json();
            if (!pdfData.success) {
                alert('Máquina guardada pero error al subir PDF instrucciones: ' + pdfData.message);
            }
        }

        // Subir PDF de regulación pendiente si lo hay
        if (_pdfRegPendiente) {
            const formData = new FormData();
            formData.append('pdf', _pdfRegPendiente);
            const pdfResp = await fetch(`/api/maquinas/${maquinaId}/pdf-regulacion`, {
                method: 'POST',
                body: formData
            });
            const pdfData = await pdfResp.json();
            if (!pdfData.success) {
                alert('Máquina guardada pero error al subir PDF regulación: ' + pdfData.message);
            }
        }

        cerrarModal('modal-maquina');
        refrescarChips();
        mostrarNotificacion(editId ? 'Máquina actualizada correctamente' : 'Máquina creada correctamente', 'success');

    } catch (error) {
        console.error('Error completo:', error);
        alert('Error al guardar la máquina: ' + error.message);
    }
}

/**
 * Editar máquina
 */
function editarMaquina(maquinaId) {
    mostrarModalMaquina(maquinaId);
}

/**
 * Eliminar máquina
 */
async function eliminarMaquina(maquinaId) {
    const maquina = dataMaquinas.find(m => m.id === maquinaId);
    const nombreMaquina = maquina ? maquina.nombre : 'esta máquina';
    
    if (!confirm(`¿Estás seguro de que quieres eliminar "${nombreMaquina}"?\n\nEsta acción eliminará también todas las asignaciones de terminales y no se puede deshacer.`)) {
        return;
    }
    
    try {
        const response = await fetch(`/api/maquinas/${maquinaId}`, {
            method: 'DELETE'
        });
        
        const data = await response.json();
        
        if (data.success) {
            refrescarChips();
            mostrarNotificacion('Máquina eliminada correctamente', 'success');
        } else {
            alert('Error: ' + data.message);
        }
    } catch (error) {
        console.error('Error:', error);
        alert('Error al eliminar la máquina');
    }
}

/**
 * Cargar asignaciones de terminales
 */
async function cargarAsignaciones() {
    try {
        // Cargar terminales disponibles
        const responseTerminales = await fetch('/api/terminales-disponibles');
        const dataTerminales = await responseTerminales.json();
        
        // Cargar máquinas para el selector
        const responseMaquinas = await fetch('/api/maquinas');
        const dataMaquinas = await responseMaquinas.json();
        
        if (dataTerminales.success && dataMaquinas.success) {
            mostrarAsignaciones(dataTerminales, dataMaquinas.maquinas);
        } else {
            document.getElementById('lista-asignaciones').innerHTML = '<p class="error">Error al cargar datos</p>';
        }
    } catch (error) {
        console.error('Error:', error);
        document.getElementById('lista-asignaciones').innerHTML = '<p class="error">Error de conexión</p>';
    }
}

/**
 * Mostrar lista de asignaciones — vista lista agrupada por puesto
 */
function mostrarAsignaciones(dataTerminales, maquinas) {
    // Actualizar estadísticas
    document.getElementById('total-terminales').textContent = `${dataTerminales.total} terminales`;
    document.getElementById('sin-asignar').textContent = `${dataTerminales.sin_asignar} sin asignar`;

    const alertElement = document.getElementById('sin-asignar');
    if (dataTerminales.sin_asignar > 0) {
        alertElement.classList.add('alert');
    } else {
        alertElement.classList.remove('alert');
    }

    const container = document.getElementById('lista-asignaciones');

    if (dataTerminales.terminales.length === 0) {
        container.innerHTML = `
            <div class="empty-state">
                <div class="empty-icon">📊</div>
                <h4>No hay terminales cargados</h4>
                <p>Sube archivos Excel con datos de cableado para ver los terminales disponibles.</p>
            </div>
        `;
        return;
    }

    // Selector de máquinas para asignación rápida
    const selectorMaquinas = maquinas.map(m =>
        `<option value="${m.id}">${m.puesto_nombre} — ${m.nombre}</option>`
    ).join('');

    // Mapa de máquina → tipo (para badges en filas)
    const tipoMapa = {};
    maquinas.forEach(m => { tipoMapa[m.id] = m.tipo_operacion || 'MANUAL'; });

    // ── Calcular estadísticas por tipo de operación ──────────────────
    const statsTotal = { MANUAL: 0, AUTOMATICA: 0, 'SEMI-AUTOMATICA': 0, sinAsignar: 0, ignorado: 0 };
    dataTerminales.terminales.forEach(t => {
        if (t.ignorado) { statsTotal.ignorado++; }
        else if (!t.asignado) { statsTotal.sinAsignar++; }
        else {
            const tipo = tipoMapa[t.asignacion.maquina_id] || 'MANUAL';
            statsTotal[tipo] = (statsTotal[tipo] || 0) + 1;
        }
    });
    const totalAsignados = statsTotal.MANUAL + statsTotal.AUTOMATICA + statsTotal['SEMI-AUTOMATICA'];
    const pct = n => totalAsignados ? Math.round(n * 100 / totalAsignados) : 0;

    const statsHTML = `
        <div class="stats-tipo-bar">
            <div class="stats-tipo-title">Distribución por tipo de operación</div>
            <div class="stats-tipo-pills">
                <div class="stp stp-manual">
                    <span class="stp-icon">🤚</span>
                    <span class="stp-label">Manual</span>
                    <span class="stp-val">${statsTotal.MANUAL}</span>
                    <span class="stp-pct">${pct(statsTotal.MANUAL)}%</span>
                </div>
                <div class="stp stp-semi">
                    <span class="stp-icon">⚡</span>
                    <span class="stp-label">Semi-Auto</span>
                    <span class="stp-val">${statsTotal['SEMI-AUTOMATICA']}</span>
                    <span class="stp-pct">${pct(statsTotal['SEMI-AUTOMATICA'])}%</span>
                </div>
                <div class="stp stp-auto">
                    <span class="stp-icon">🤖</span>
                    <span class="stp-label">Automática</span>
                    <span class="stp-val">${statsTotal.AUTOMATICA}</span>
                    <span class="stp-pct">${pct(statsTotal.AUTOMATICA)}%</span>
                </div>
                ${statsTotal.sinAsignar > 0 ? `<div class="stp stp-none">
                    <span class="stp-icon">⚠️</span>
                    <span class="stp-label">Sin asignar</span>
                    <span class="stp-val">${statsTotal.sinAsignar}</span>
                    <span class="stp-pct"></span>
                </div>` : ''}
            </div>
            <div class="stats-tipo-barra">
                ${statsTotal.MANUAL    > 0 ? `<div class="stb-seg manual"    style="width:${pct(statsTotal.MANUAL)}%"    title="Manual ${pct(statsTotal.MANUAL)}%"></div>` : ''}
                ${statsTotal['SEMI-AUTOMATICA'] > 0 ? `<div class="stb-seg semi" style="width:${pct(statsTotal['SEMI-AUTOMATICA'])}%" title="Semi-Auto ${pct(statsTotal['SEMI-AUTOMATICA'])}%"></div>` : ''}
                ${statsTotal.AUTOMATICA > 0 ? `<div class="stb-seg auto"    style="width:${pct(statsTotal.AUTOMATICA)}%" title="Automática ${pct(statsTotal.AUTOMATICA)}%"></div>` : ''}
            </div>
        </div>`;

    // Agrupar terminales: asignados por puesto, después sin asignar, después ignorados
    const grupos = {};
    const sinAsignarList = [];
    const ignoradosList = [];

    dataTerminales.terminales.forEach(t => {
        if (t.ignorado) {
            ignoradosList.push(t);
        } else if (t.asignado) {
            const key = t.asignacion.puesto_nombre;
            if (!grupos[key]) grupos[key] = [];
            grupos[key].push(t);
        } else {
            sinAsignarList.push(t);
        }
    });

    // Generar HTML de grupos asignados
    const gruposHTML = Object.entries(grupos).map(([puestoNombre, lista]) => `
        <div class="tl-group" data-grupo="${puestoNombre}">
            <div class="tl-group-header" onclick="toggleGrupo(this.parentElement)">
                <span class="tl-group-stripe asignado"></span>
                <span class="tl-group-name">${puestoNombre}</span>
                <span class="tl-group-count">${lista.length} terminal${lista.length !== 1 ? 'es' : ''}</span>
                <span class="tl-group-arrow">▼</span>
            </div>
            <div class="tl-rows">
                ${lista.map(t => {
                    const mTipo = t.asignacion ? tipoMapa[t.asignacion.maquina_id] || 'MANUAL' : 'MANUAL';
                    const mTipoCls = mTipo === 'AUTOMATICA' ? 'automatica' : mTipo === 'SEMI-AUTOMATICA' ? 'semi' : 'manual';
                    const mTipoIcon = mTipo === 'AUTOMATICA' ? '🤖' : mTipo === 'SEMI-AUTOMATICA' ? '⚡' : '🤚';
                    return `
                    <div class="terminal-row asignado"
                         data-terminal="${t.terminal}"
                         data-estado="asignados">
                        <span class="tr-check-spacer"></span>
                        ${imgThumb(t)}
                        <span class="tr-dot asignado"></span>
                        <span class="tr-code">${t.terminal}</span>
                        <span class="tr-assign asignado">${t.asignacion.puesto_nombre} · ${t.asignacion.maquina_nombre}</span>
                        <span class="badge-tipo ${mTipoCls}" style="font-size:0.62rem;padding:1px 6px;">${mTipoIcon} ${mTipo}</span>
                        ${gavetaChip(t)}
                        <span class="tr-badge asignado">Asignado</span>
                        <button class="btn-desvincular" onclick="desasignarTerminal('${t.terminal}')" title="Desasignar">✕</button>
                        <button class="btn-ignorar" onclick="event.stopPropagation();toggleIgnorarTerminal('${t.terminal}', true)" title="Desactivar terminal">🚫 Desactivar</button>
                    </div>`; }).join('')}
            </div>
        </div>
    `).join('');

    // Grupo sin asignar
    const sinAsignarHTML = sinAsignarList.length > 0 ? `
        <div class="tl-group" data-grupo="sin-asignar">
            <div class="tl-group-header" onclick="toggleGrupo(this.parentElement)">
                <span class="tl-group-stripe sin-asignar"></span>
                <span class="tl-group-name">SIN ASIGNAR</span>
                <span class="tl-group-count">${sinAsignarList.length} terminal${sinAsignarList.length !== 1 ? 'es' : ''}</span>
                <span class="tl-group-arrow">▼</span>
            </div>
            <div class="tl-rows">
                ${sinAsignarList.map(t => `
                    <div class="terminal-row sin-asignar"
                         data-terminal="${t.terminal}"
                         data-estado="sin-asignar"
                         onclick="toggleSeleccionTerminal(this)">
                        <span class="tr-check"></span>
                        ${imgThumb(t)}
                        <span class="tr-dot sin-asignar"></span>
                        <span class="tr-code">${t.terminal}</span>
                        <span class="tr-assign sin-asignar">sin asignar</span>
                        ${gavetaChip(t)}
                        <span class="tr-badge sin-asignar">Pendiente</span>
                        <button class="btn-ignorar" onclick="event.stopPropagation();toggleIgnorarTerminal('${t.terminal}', true)" title="Desactivar este terminal">🚫 Desactivar</button>
                    </div>
                `).join('')}
            </div>
        </div>
    ` : '';

    // Grupo ignorados
    const ignoradosHTML = ignoradosList.length > 0 ? `
        <div class="tl-group" data-grupo="ignorados">
            <div class="tl-group-header" onclick="toggleGrupo(this.parentElement)">
                <span class="tl-group-stripe" style="background:rgba(100,116,139,.5)"></span>
                <span class="tl-group-name" style="color:var(--text-muted)">DESACTIVADOS</span>
                <span class="tl-group-count">${ignoradosList.length} terminal${ignoradosList.length !== 1 ? 'es' : ''}</span>
                <span class="tl-group-arrow">▼</span>
            </div>
            <div class="tl-rows">
                ${ignoradosList.map(t => `
                    <div class="terminal-row ignorado"
                         data-terminal="${t.terminal}"
                         data-estado="ignorados">
                        <span class="tr-check-spacer"></span>
                        ${imgThumb(t)}
                        <span class="tr-dot"></span>
                        <span class="tr-code">${t.terminal}</span>
                        <span class="tr-assign" style="color:var(--text-dim);font-style:italic">desactivado</span>
                        <span class="tr-badge ignorado">Desactivado</span>
                        <button class="btn-ignorar activo" onclick="event.stopPropagation();toggleIgnorarTerminal('${t.terminal}', false)" title="Reactivar terminal">✓ Activar</button>
                    </div>
                `).join('')}
            </div>
        </div>
    ` : '';

    container.innerHTML = `
        ${statsHTML}
        <div class="asignacion-rapida">
            <h4>Asignación Rápida</h4>
            <div class="asignacion-controles">
                <select id="maquina-destino">
                    <option value="">Selecciona una máquina...</option>
                    ${selectorMaquinas}
                </select>
                <button class="btn btn-primary" onclick="asignarSeleccionados()">
                    Asignar Seleccionados
                </button>
            </div>
        </div>
        <div class="terminales-list" id="terminales-grid">
            ${gruposHTML}
            ${sinAsignarHTML}
            ${ignoradosHTML}
        </div>
    `;

    if (_maquinaDestinoPendiente) {
        const sel = document.getElementById('maquina-destino');
        if (sel) { sel.value = _maquinaDestinoPendiente; sel.focus(); }
        _maquinaDestinoPendiente = null;
    }

    aplicarFiltros();
}

/**
 * Aplicar filtros de visualización
 */
function aplicarFiltros() {
    const filtroEstado = document.getElementById('filtro-estado').value;
    const busqueda = document.getElementById('buscar-terminal').value.toLowerCase().trim();

    // Mostrar/ocultar grupos según filtro de estado
    document.querySelectorAll('.tl-group').forEach(grupo => {
        const g = grupo.dataset.grupo;
        let mostrarGrupo = true;

        if (filtroEstado === 'asignados'   && (g === 'sin-asignar' || g === 'ignorados')) mostrarGrupo = false;
        if (filtroEstado === 'sin-asignar' && (g !== 'sin-asignar')) mostrarGrupo = false;
        if (filtroEstado === 'ignorados'   && (g !== 'ignorados')) mostrarGrupo = false;
        // En modo 'todos' ocultar ignorados a menos que se pida explícitamente
        if (filtroEstado === 'todos'       && g === 'ignorados') mostrarGrupo = false;

        grupo.style.display = mostrarGrupo ? '' : 'none';
    });

    // Filtrar filas individuales por búsqueda
    document.querySelectorAll('.terminal-row').forEach(row => {
        const codigo = row.dataset.terminal ? row.dataset.terminal.toLowerCase() : '';
        const estadoRow = row.dataset.estado;
        let visible = true;

        if (filtroEstado === 'asignados'   && estadoRow !== 'asignados') visible = false;
        if (filtroEstado === 'sin-asignar' && estadoRow !== 'sin-asignar') visible = false;
        if (filtroEstado === 'ignorados'   && estadoRow !== 'ignorados') visible = false;
        if (filtroEstado === 'todos'       && estadoRow === 'ignorados') visible = false;
        if (busqueda && !codigo.includes(busqueda)) visible = false;

        row.style.display = visible ? '' : 'none';
    });

    // Ocultar grupos que tienen todas sus filas ocultas (por búsqueda)
    if (busqueda) {
        document.querySelectorAll('.tl-group').forEach(grupo => {
            const filas = grupo.querySelectorAll('.terminal-row');
            const hayVisibles = Array.from(filas).some(r => r.style.display !== 'none');
            grupo.style.display = hayVisibles ? '' : 'none';
        });
    }
}

/**
 * Colapsar/expandir un grupo
 */
function toggleGrupo(grupoEl) {
    grupoEl.classList.toggle('collapsed');
}

/**
 * Asignar terminales seleccionados
 */
async function asignarSeleccionados() {
    const maquinaId = document.getElementById('maquina-destino').value;
    if (!maquinaId) {
        alert('Selecciona una máquina de destino');
        return;
    }
    
    const seleccionadas = document.querySelectorAll('.terminal-row.seleccionado');
    if (seleccionadas.length === 0) {
        alert('Pulsa sobre las tarjetas de terminal que quieras asignar');
        return;
    }
    
    const terminales = Array.from(seleccionadas).map(card => card.dataset.terminal);
    
    try {
        const fallos = [];
        let ok = 0;
        for (const terminal of terminales) {
            let data = null;
            try {
                const resp = await fetch('/api/asignar-terminal', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ terminal, maquina_id: maquinaId })
                });
                data = await resp.json();
            } catch (e) {
                data = { success: false, message: 'sin respuesta del servidor' };
            }
            if (data && data.success) ok++;
            else fallos.push(`${terminal}: ${(data && data.message) || 'error'}`);
        }

        if (ok > 0) {
            mostrarNotificacion(`${ok} terminal${ok !== 1 ? 'es' : ''} asignado${ok !== 1 ? 's' : ''} correctamente`, 'success');
        }
        if (fallos.length) {
            alert('No se pudieron asignar:\n' + fallos.join('\n'));
        }
        cargarAsignaciones();
        refrescarChips();   // chips de máquinas y de puestos

    } catch (error) {
        console.error('Error:', error);
        alert('Error al asignar terminales');
    }
}

/**
 * Desasignar terminal
 */
async function desasignarTerminal(terminal) {
    if (!confirm(`¿Estás seguro de desasignar el terminal ${terminal}?`)) {
        return;
    }
    
    try {
        const response = await fetch('/api/desasignar-terminal', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ terminal })
        });
        
        const data = await response.json();
        
        if (data.success) {
            mostrarNotificacion(data.message, 'success');
            cargarAsignaciones();
            refrescarChips();
        } else {
            alert('Error: ' + data.message);
        }

    } catch (error) {
        console.error('Error:', error);
        alert('Error al desasignar terminal');
    }
}

/**
 * Mostrar asignación rápida para un terminal específico
 */
function mostrarAsignacionRapida(terminal) {
    const row = document.querySelector(`.terminal-row[data-terminal="${terminal}"]`);
    if (row) toggleSeleccionTerminal(row);
    const dest = document.getElementById('maquina-destino');
    if (dest) dest.focus();
}

function toggleSeleccionTerminal(row) {
    row.classList.toggle('seleccionado');
}

/**
 * Activar o desactivar (ignorar) un terminal
 */
async function toggleIgnorarTerminal(terminal, ignorar) {
    try {
        const resp = await fetch('/api/terminal-ignorar', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ terminal, ignorar })
        });
        const data = await resp.json();
        if (data.success) {
            mostrarNotificacion(data.message, 'success');
            cargarAsignaciones();
        } else {
            alert('Error: ' + data.message);
        }
    } catch (e) {
        console.error(e);
        alert('Error de conexión');
    }
}

// ================================
// IMÁGENES DE TERMINALES
// ================================

/** Genera el HTML del thumbnail o placeholder para una fila */
function imgThumb(t) {
    const cod = t.terminal;
    if (t.imagen_data) {
        return `<span class="tr-img-wrap" onclick="event.stopPropagation();abrirModalImagen('${cod}')" title="Ver/editar imagen">
                    <img class="tr-img" src="${t.imagen_data}" alt="${cod}">
                </span>`;
    }
    return `<span class="tr-img-placeholder" onclick="event.stopPropagation();abrirModalImagen('${cod}')" title="Añadir imagen">📷</span>`;
}

/** Genera el chip de gaveta para una fila.
 *
 * Solo lectura a propósito: la configuración (terminal -> gaveta -> LED ->
 * RFID) vive únicamente en Admin -> Pick-to-Light, para que nunca haya dos
 * sitios distintos tocando la misma asignación. El clic lleva directo al
 * puesto y canal de este terminal en esa pantalla.
 */
function gavetaChip(t) {
    const cod = t.terminal;
    if (t.gaveta) {
        const luz = t.led ? ` 💡${t.led}` : '';
        const rfid = t.ptl_rfid ? ' 🏷️' : '';
        const titulo = `Pick-to-Light: Gaveta ${t.gaveta}` +
                      (t.led ? ` · Canal ${t.led}` : ' · sin canal') +
                      (t.led ? (t.ptl_rfid ? ' · RFID configurado' : ' · sin RFID') : '') +
                      ' — clic para abrir Pick-to-Light';
        return `<span class="tr-gaveta" onclick="event.stopPropagation();abrirPickToLight('${cod}')" title="${titulo}">📦 ${t.gaveta}${luz}${rfid}</span>`;
    }
    return `<span class="tr-gaveta empty" onclick="event.stopPropagation();abrirPickToLight('${cod}')" title="Sin gaveta — clic para asignarla en Pick-to-Light">📦 Asignar en Pick-to-Light</span>`;
}

/** Abre Admin -> Pick-to-Light directamente en el puesto y canal de este terminal. */
function abrirPickToLight(codigo) {
    window.open(`/admin?ptl_terminal=${encodeURIComponent(codigo)}`, '_blank');
}

let _imgTerminalActual = null;   // código del terminal en edición
let _imgNuevoDataUrl   = null;   // data URL pendiente de guardar

/** Abre el modal de imagen para un terminal */
function abrirModalImagen(codigo) {
    _imgTerminalActual = codigo;
    _imgNuevoDataUrl   = null;

    document.getElementById('modal-img-titulo').textContent = `Imagen · ${codigo}`;
    document.getElementById('img-file-input').value = '';
    document.getElementById('img-btn-save').disabled = true;

    // Buscar imagen actual en el DOM (thumbnail ya renderizado)
    const row = document.querySelector(`.terminal-row[data-terminal="${codigo}"]`);
    const imgEl = row ? row.querySelector('.tr-img') : null;
    const box   = document.getElementById('img-preview-box');
    const btnDel = document.getElementById('img-btn-delete');

    if (imgEl) {
        box.innerHTML = `<img src="${imgEl.src}" alt="${codigo}">`;
        btnDel.style.display = '';
    } else {
        box.innerHTML = `<span class="img-preview-empty">📷</span>`;
        btnDel.style.display = 'none';
    }

    document.getElementById('modal-img-terminal').classList.add('active');
}

/** Cuando el usuario selecciona un archivo */
function imgOnFileSelected(input) {
    const file = input.files[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = function(e) {
        const img = new Image();
        img.onload = function() {
            // Resize manteniendo proporción, lado máximo 600 px, JPEG 85 %
            const MAX = 600;
            let w = img.width, h = img.height;
            if (w >= h) { if (w > MAX) { h = Math.round(h * MAX / w); w = MAX; } }
            else         { if (h > MAX) { w = Math.round(w * MAX / h); h = MAX; } }

            const canvas = document.createElement('canvas');
            canvas.width  = w;
            canvas.height = h;
            const ctx = canvas.getContext('2d');
            ctx.drawImage(img, 0, 0, w, h);

            const dataUrl = canvas.toDataURL('image/jpeg', 0.85);
            const kb = Math.round(dataUrl.length * 0.75 / 1024);

            if (kb > 300) {
                alert(`La imagen comprimida pesa ${kb} KB (máx 300 KB).\nPor favor usa una imagen más pequeña.`);
                return;
            }

            _imgNuevoDataUrl = dataUrl;
            document.getElementById('img-preview-box').innerHTML = `<img src="${dataUrl}" alt="preview">`;
            document.getElementById('img-btn-save').disabled = false;
        };
        img.src = e.target.result;
    };
    reader.readAsDataURL(file);
}

/** Guarda la imagen en la API */
async function imgGuardar() {
    if (!_imgNuevoDataUrl || !_imgTerminalActual) return;
    try {
        const resp = await fetch(`/api/terminal-imagen/${encodeURIComponent(_imgTerminalActual)}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ imagen_data: _imgNuevoDataUrl })
        });
        const data = await resp.json();
        if (data.success) {
            cerrarModal('modal-img-terminal');
            cargarAsignaciones();   // refresca para mostrar el nuevo thumbnail
        } else {
            alert('Error: ' + data.message);
        }
    } catch (e) {
        alert('Error de conexión al guardar la imagen');
    }
}

/** Elimina la imagen del terminal */
async function imgEliminar() {
    if (!_imgTerminalActual) return;
    if (!confirm(`¿Eliminar la imagen del terminal ${_imgTerminalActual}?`)) return;
    try {
        const resp = await fetch(`/api/terminal-imagen/${encodeURIComponent(_imgTerminalActual)}`, {
            method: 'DELETE'
        });
        const data = await resp.json();
        if (data.success) {
            cerrarModal('modal-img-terminal');
            cargarAsignaciones();
        } else {
            alert('Error: ' + data.message);
        }
    } catch (e) {
        alert('Error de conexión al eliminar la imagen');
    }
}

// ================================
// ANÁLISIS POR CORTE DE CABLE
// ================================

let _analisisData = null;

async function cargarAnalisis() {
    const container = document.getElementById('lista-analisis');
    const globalEl  = document.getElementById('analisis-global');
    container.innerHTML = '<div class="loading">🔄 Calculando estadísticas...</div>';
    globalEl.style.display = 'none';
    try {
        const resp = await fetch('/api/estadisticas-tipo-operacion');
        const data = await resp.json();
        if (!data.success) {
            container.innerHTML = '<p class="error">Error al cargar estadísticas</p>';
            return;
        }
        _analisisData = data;
        renderAnalisis(data);
    } catch (e) {
        container.innerHTML = '<p class="error">Error de conexión</p>';
    }
}

function ordenarAnalisis() {
    if (_analisisData) renderAnalisis(_analisisData);
}

function renderAnalisis(data) {
    const container = document.getElementById('lista-analisis');
    const globalEl  = document.getElementById('analisis-global');
    const orden     = document.getElementById('analisis-orden')?.value || 'nombre';

    if (!data.por_archivo || data.por_archivo.length === 0) {
        container.innerHTML = `
            <div class="empty-state">
                <div class="empty-icon">📊</div>
                <h4>Sin datos</h4>
                <p>No hay archivos de corte activos o no tienen terminales.</p>
            </div>`;
        return;
    }

    // ── Bloque global ──────────────────────────────────────────────
    const g = data.global;
    const totalAsig = g.MANUAL + g.AUTOMATICA + (g['SEMI-AUTOMATICA'] || 0);
    const gPct = n => totalAsig ? Math.round(n * 100 / totalAsig) : 0;

    globalEl.style.display = '';
    globalEl.innerHTML = `
        <div class="analisis-global-row">
            <div><span class="ag-label">TOTAL TERMINALES</span><br><span class="ag-val">${g.total}</span></div>
            <div class="analisis-global-sep"></div>
            <div><span class="ag-label">🤚 Manual</span><br><span class="ag-val">${g.MANUAL}</span> <span class="ag-pct">${gPct(g.MANUAL)}%</span></div>
            <div class="analisis-global-sep"></div>
            <div><span class="ag-label">⚡ Semi-Auto</span><br><span class="ag-val">${g['SEMI-AUTOMATICA']||0}</span> <span class="ag-pct">${gPct(g['SEMI-AUTOMATICA']||0)}%</span></div>
            <div class="analisis-global-sep"></div>
            <div><span class="ag-label">🤖 Automática</span><br><span class="ag-val">${g.AUTOMATICA}</span> <span class="ag-pct">${gPct(g.AUTOMATICA)}%</span></div>
            <div class="analisis-global-sep"></div>
            <div><span class="ag-label" style="color:#fcd34d;">⚠️ Sin asignar</span><br><span class="ag-val" style="color:#fcd34d;">${g.sin_asignar}</span></div>
        </div>
        <div style="padding:0 16px 14px;">
            <div class="analisis-barra" style="height:8px;">
                ${g.MANUAL      > 0 ? `<div class="stb-seg manual" style="width:${gPct(g.MANUAL)}%"></div>` : ''}
                ${(g['SEMI-AUTOMATICA']||0) > 0 ? `<div class="stb-seg semi" style="width:${gPct(g['SEMI-AUTOMATICA']||0)}%"></div>` : ''}
                ${g.AUTOMATICA  > 0 ? `<div class="stb-seg auto"   style="width:${gPct(g.AUTOMATICA)}%"></div>` : ''}
            </div>
            <div style="margin-top:8px;font-size:0.75rem;color:var(--text-muted);">Terminales distintos que se colocan en esta área, sin los desactivados ni los que solo llevan asterisco. Cada tarjeta cuenta los de su corte, así que un terminal usado en varios cortes aparece en todas ellas. Pulsa una tarjeta para ver su listado en IFA.</div>
        </div>`;

    // ── Ordenar ────────────────────────────────────────────────────
    const lista = [...data.por_archivo];
    const pct = (n, total) => total ? Math.round(n * 100 / total) : 0;
    lista.sort((a, b) => {
        const totA = a.manual + a.semi + a.automatica || 1;
        const totB = b.manual + b.semi + b.automatica || 1;
        switch (orden) {
            case 'total':      return b.total - a.total;
            case 'manual_pct': return pct(b.manual, totB) - pct(a.manual, totA);
            case 'auto_pct':   return pct(b.automatica, totB) - pct(a.automatica, totA);
            case 'semi_pct':   return pct(b.semi, totB) - pct(a.semi, totA);
            case 'sin_pct':    return pct(b.sin_asignar, b.total) - pct(a.sin_asignar, a.total);
            default:           return a.nombre.localeCompare(b.nombre);
        }
    });

    // ── Render cards ───────────────────────────────────────────────
    container.innerHTML = `<div class="analisis-grid">${lista.map(item => {
        const tot   = item.total || 1;
        const asig  = item.manual + item.semi + item.automatica || 1;
        const wM    = pct(item.manual,     tot);
        const wS    = pct(item.semi,       tot);
        const wA    = pct(item.automatica, tot);
        const wN    = pct(item.sin_asignar, tot);
        const pM    = pct(item.manual,     asig);
        const pS    = pct(item.semi,       asig);
        const pA    = pct(item.automatica, asig);

        // Nombre corto: quitar fecha tipo _YYYYMMDD o _vX al final
        const nombreCorto = item.nombre.replace(/_\d{8}(_v\d+)?$/i, '').replace(/_v\d+$/i, '');

        return `
        <div class="analisis-card analisis-card-link" role="button" tabindex="0" data-codigo="${_ifaEsc(item.codigo)}"
             title="Ver el listado de este corte en IFA"
             onclick="irIfaCorte(this.dataset.codigo)"
             onkeydown="if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); irIfaCorte(this.dataset.codigo); }">
            <div class="analisis-card-header">
                <span class="analisis-card-nombre" title="${item.archivo}">${nombreCorto}</span>
                <span class="analisis-card-total">${item.total} terminales</span>
            </div>
            <div class="analisis-barra">
                ${wM > 0 ? `<div class="stb-seg manual" style="width:${wM}%" title="Manual ${wM}%"></div>` : ''}
                ${wS > 0 ? `<div class="stb-seg semi"   style="width:${wS}%" title="Semi-Auto ${wS}%"></div>` : ''}
                ${wA > 0 ? `<div class="stb-seg auto"   style="width:${wA}%" title="Automática ${wA}%"></div>` : ''}
                ${wN > 0 ? `<div class="stb-seg" style="width:${wN}%;background:rgba(100,116,139,.5);" title="Sin asignar ${wN}%"></div>` : ''}
            </div>
            <div class="analisis-pills">
                ${item.manual > 0      ? `<div class="analisis-pill manual"><span>🤚</span><span class="ap-val">${item.manual}</span><span class="ap-pct">${pM}%</span></div>` : ''}
                ${item.semi > 0        ? `<div class="analisis-pill semi"><span>⚡</span><span class="ap-val">${item.semi}</span><span class="ap-pct">${pS}%</span></div>` : ''}
                ${item.automatica > 0  ? `<div class="analisis-pill auto"><span>🤖</span><span class="ap-val">${item.automatica}</span><span class="ap-pct">${pA}%</span></div>` : ''}
                ${item.sin_asignar > 0 ? `<div class="analisis-pill none"><span>⚠️</span><span class="ap-val">${item.sin_asignar}</span><span class="ap-pct">${wN}%</span></div>` : ''}
            </div>
        </div>`;
    }).join('')}</div>`;
}

// ================================
// IFA: TERMINALES POR CORTE PARA SAP
// ================================

let _ifaData = null;
let _ifaCorteAlEntrar = null;

function _ifaEsc(valor) {
    const div = document.createElement('div');
    div.textContent = valor == null ? '' : String(valor);
    return div.innerHTML.replace(/"/g, '&quot;');
}

/** Desde una tarjeta de Análisis: abre IFA con ese corte ya elegido. */
function irIfaCorte(codigo) {
    if (_ifaData) {
        document.getElementById('ifa-corte').value = codigo;
        renderIfa();
    } else {
        _ifaCorteAlEntrar = codigo;
    }
    gpNav('ifa');
    window.scrollTo(0, 0);
}

async function cargarIfa() {
    const container = document.getElementById('lista-ifa');
    container.className = 'loading';
    container.textContent = '🔄 Calculando terminales...';
    try {
        const resp = await fetch('/api/ifa/terminales-por-corte');
        const data = await resp.json();
        if (!data.success) {
            container.className = '';
            container.innerHTML = `<p class="error">${_ifaEsc(data.message || 'Error al cargar IFA')}</p>`;
            return;
        }
        _ifaData = data;
        _ifaRellenarCortes(data.cortes);
        renderIfa();
    } catch (e) {
        container.className = '';
        container.innerHTML = '<p class="error">Error de conexión</p>';
    }
}

function _ifaRellenarCortes(cortes) {
    const select = document.getElementById('ifa-corte');
    const elegido = _ifaCorteAlEntrar || select.value;
    _ifaCorteAlEntrar = null;
    const codigos = cortes.map(c => c.codigo).sort();
    select.innerHTML = '<option value="">Todos los cortes</option>'
        + codigos.map(c => `<option value="${_ifaEsc(c)}">${_ifaEsc(c)}</option>`).join('');
    if (codigos.includes(elegido)) select.value = elegido;
}

function renderIfa() {
    if (!_ifaData) return;
    const container = document.getElementById('lista-ifa');
    container.className = '';

    const corte = document.getElementById('ifa-corte').value;
    const verPaneles = document.getElementById('ifa-ver-paneles').checked;
    const cortes = _ifaData.cortes.filter(c => !corte || c.codigo === corte);

    const avisos = _ifaData.avisos.filter(a => !corte || a.codigo === corte).map(a => `
        <div class="ifa-aviso">⚠️ <strong>${_ifaEsc(a.codigo)}</strong>: ${_ifaEsc(a.motivo)} (${_ifaEsc(a.archivo)}).</div>`).join('');

    if (cortes.length === 0) {
        container.innerHTML = avisos + `
            <div class="empty-state">
                <div class="empty-icon">📋</div>
                <h4>Sin datos</h4>
                <p>No hay cortes activos.</p>
            </div>`;
        return;
    }

    container.innerHTML = avisos + cortes.map(c => {
        const codigo = c.codigo;
        const lista = _ifaData.filas.filter(f => f.codigo === codigo);
        const retractiles = _ifaData.retractiles.filter(r => r.codigo === codigo);
        const totalMm = retractiles.reduce((suma, r) => suma + r.mm, 0);
        const colocados = lista.filter(f => f.colocados > 0);
        const totalIfa = lista.reduce((suma, f) => suma + f.colocados, 0);
        const totalPaneles = lista.reduce((suma, f) => suma + f.paneles, 0);
        const totalPendientes = lista.reduce((suma, f) => suma + f.pendientes, 0);
        const visibles = lista
            .filter(f => verPaneles || f.colocados > 0)
            .sort((a, b) => b.colocados - a.colocados || a.terminal.localeCompare(b.terminal));

        return `
        <div class="card ifa-corte">
            <div class="ifa-corte-head">
                <div>
                    <div class="ifa-corte-codigo">${_ifaEsc(codigo)}</div>
                    <div class="ifa-corte-archivo">${_ifaEsc(c.archivo)}</div>
                </div>
                <div class="ifa-corte-totales">
                    <span><strong>${colocados.length}</strong> terminales distintos</span>
                    <span><strong>${totalIfa}</strong> uds. en IFA</span>
                    <span><strong>${totalPaneles}</strong> uds. en paneles</span>
                    <span><strong>${totalMm}</strong> mm de retráctil</span>
                </div>
            </div>
            ${totalPendientes > 0 ? `<div class="ifa-aviso">⚠️ Hay <strong>${totalPendientes}</strong> uds. que los operarios han propuesto no poner y siguen sin aprobar. Están incluidas en «Cantidad IFA»: si se aprueban, esa cantidad baja. Se resuelven en Admin → Propuestas de engastado.</div>` : ''}
            <h4 class="ifa-subtitulo">Terminales</h4>
            <div class="ifa-tabla-wrap">
                <table class="ifa-tabla">
                    <thead><tr><th>Referencia</th><th class="num">Cantidad IFA</th><th class="num">Cantidad paneles</th><th class="num">Pendientes de aprobar</th><th>Máquina</th></tr></thead>
                    <tbody>
                        ${visibles.map(f => `
                        <tr class="${f.colocados > 0 ? '' : 'ifa-solo-paneles'}">
                            <td class="ifa-terminal">${_ifaEsc(f.terminal)}</td>
                            <td class="num">${f.colocados}</td>
                            <td class="num">${f.paneles}</td>
                            <td class="num${f.pendientes > 0 ? ' ifa-pendiente' : ''}">${f.pendientes}</td>
                            <td>${f.maquina ? _ifaEsc(f.maquina) : '<span class="ifa-sin-maquina">Sin asignar</span>'}</td>
                        </tr>`).join('')}
                    </tbody>
                </table>
            </div>
            <h4 class="ifa-subtitulo">Retráctil de preparación de mangueras</h4>
            ${c.propuestas_mangueras > 0 ? `<div class="ifa-aviso">⚠️ Hay <strong>${c.propuestas_mangueras}</strong> propuestas de mangueras sin resolver en este corte: si se aprueban, estos mm pueden cambiar.</div>` : ''}
            ${retractiles.length === 0 ? '<p class="ifa-vacio">Este corte no lleva retráctil en sus mangueras.</p>' : `
            <div class="ifa-tabla-wrap">
                <table class="ifa-tabla">
                    <thead><tr><th>Referencia</th><th class="num">Total mm</th><th class="num">Piezas</th></tr></thead>
                    <tbody>
                        ${retractiles.map(r => `
                        <tr>
                            <td class="ifa-terminal">${_ifaEsc(r.retractil)}</td>
                            <td class="num">${r.mm}</td>
                            <td class="num">${r.piezas}</td>
                        </tr>`).join('')}
                    </tbody>
                </table>
            </div>`}
        </div>`;
    }).join('');
}

function exportarExcelIfa() {
    const corte = document.getElementById('ifa-corte').value;
    window.location.href = '/api/ifa/export-excel' + (corte ? '?codigo=' + encodeURIComponent(corte) : '');
}

// ================================
// PDF DE MÁQUINAS
// ================================

/** Cuando el usuario selecciona un PDF desde el input */
function pdfOnFileSelected(input) {
    const file = input.files[0];
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.pdf')) {
        alert('Solo se aceptan archivos PDF.');
        return;
    }
    _pdfPendiente = file;
    document.getElementById('pdf-drop-area').style.display = 'none';
    document.getElementById('pdf-nombre-display').textContent = file.name;
    document.getElementById('pdf-info-bar').style.display = 'flex';
}

/** Quitar PDF pendiente (aún no subido) */
function pdfEliminarPendiente() {
    _pdfPendiente = null;
    document.getElementById('pdf-file-input').value = '';
    document.getElementById('pdf-info-bar').style.display = 'none';
    document.getElementById('pdf-drop-area').style.display = '';
    document.getElementById('pdf-drop-area').classList.remove('tiene-pdf');
    document.getElementById('pdf-drop-area').textContent = '📄 Clic para adjuntar PDF de instrucciones';
}

/** Ver el PDF ya guardado en el servidor */
function pdfVerExistente() {
    if (!_pdfMaquinaIdActual) return;
    window.open(`/api/maquinas/${_pdfMaquinaIdActual}/pdf`, '_blank');
}

/** Eliminar el PDF ya guardado en el servidor */
async function pdfEliminarExistente() {
    if (!_pdfMaquinaIdActual) return;
    if (!confirm('¿Eliminar el PDF de instrucciones de esta máquina?')) return;
    try {
        const resp = await fetch(`/api/maquinas/${_pdfMaquinaIdActual}/pdf`, { method: 'DELETE' });
        const data = await resp.json();
        if (data.success) {
            document.getElementById('pdf-existente-bar').style.display = 'none';
            document.getElementById('pdf-drop-area').style.display = '';
            document.getElementById('pdf-drop-area').classList.remove('tiene-pdf');
            document.getElementById('pdf-drop-area').textContent = '📄 Clic para adjuntar PDF de instrucciones';
            mostrarNotificacion('PDF eliminado correctamente', 'success');
            cargarMaquinas();
        } else {
            alert('Error: ' + data.message);
        }
    } catch (e) {
        alert('Error de conexión al eliminar el PDF');
    }
}

/** Abrir el PDF de una máquina desde la card */
function verPdfMaquina(maquinaId) {
    window.open(`/api/maquinas/${maquinaId}/pdf`, '_blank');
}

// ── PDF Regulación ─────────────────────────────────────────────────

/** Mostrar/ocultar sección PDF regulación según el toggle */
function toggleRegulacion(checked) {
    document.getElementById('pdf-reg-group').style.display = checked ? '' : 'none';
}

function pdfRegOnFileSelected(input) {
    const file = input.files[0];
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.pdf')) {
        alert('Solo se aceptan archivos PDF.');
        return;
    }
    _pdfRegPendiente = file;
    document.getElementById('pdf-reg-drop-area').style.display = 'none';
    document.getElementById('pdf-reg-nombre-display').textContent = file.name;
    document.getElementById('pdf-reg-info-bar').style.display = 'flex';
}

function pdfRegEliminarPendiente() {
    _pdfRegPendiente = null;
    document.getElementById('pdf-reg-file-input').value = '';
    document.getElementById('pdf-reg-info-bar').style.display = 'none';
    document.getElementById('pdf-reg-drop-area').style.display = '';
    document.getElementById('pdf-reg-drop-area').textContent = '🔧 Clic para adjuntar PDF de regulación';
}

function pdfRegVerExistente() {
    if (!_pdfMaquinaIdActual) return;
    window.open(`/api/maquinas/${_pdfMaquinaIdActual}/pdf-regulacion`, '_blank');
}

async function pdfRegEliminarExistente() {
    if (!_pdfMaquinaIdActual) return;
    if (!confirm('¿Eliminar el PDF de regulación de esta máquina?')) return;
    try {
        const resp = await fetch(`/api/maquinas/${_pdfMaquinaIdActual}/pdf-regulacion`, { method: 'DELETE' });
        const data = await resp.json();
        if (data.success) {
            document.getElementById('pdf-reg-existente-bar').style.display = 'none';
            document.getElementById('pdf-reg-drop-area').style.display = '';
            document.getElementById('pdf-reg-drop-area').textContent = '🔧 Clic para adjuntar PDF de regulación';
            mostrarNotificacion('PDF de regulación eliminado', 'success');
            cargarMaquinas();
        } else {
            alert('Error: ' + data.message);
        }
    } catch (e) {
        alert('Error de conexión al eliminar el PDF de regulación');
    }
}

// ================================
// GAVETAS DE TERMINALES
// ================================

// ================================
// FUNCIONES AUXILIARES
// ================================

/**
 * Cerrar modal
 */
function cerrarModal(modalId) {
    document.getElementById(modalId).classList.remove('active');
}

/**
 * Mostrar notificación
 */
function mostrarNotificacion(mensaje, tipo = 'info') {
    // Implementación simple con alert por ahora
    // En el futuro se puede mejorar con toast notifications
    alert(mensaje);
}

// ================================
// INICIALIZACIÓN
// ================================

// Inicializar al cargar la página
document.addEventListener('DOMContentLoaded', function() {
    // Cargar puestos por defecto
    cargarPuestos();
    
    // Event listeners para cerrar modales con escape
    document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape') {
            document.querySelectorAll('.modal.active').forEach(modal => {
                modal.classList.remove('active');
            });
        }
    });
    
    // Event listeners para cerrar modales haciendo clic fuera
    document.querySelectorAll('.modal').forEach(modal => {
        modal.addEventListener('click', function(e) {
            if (e.target === modal) {
                modal.classList.remove('active');
            }
        });
    });
});

// ================================
// KANBAN DE STOCK
// ================================

let _kanbanData     = null;
let _kanbanArchivos = [];   // orden de archivos para las columnas

async function cargarKanban() {
    const container = document.getElementById('lista-kanban');
    container.classList.add('loading');
    container.textContent = '🔄 Cargando...';
    try {
        const resp = await fetch('/api/kanban-terminales');
        const data = await resp.json();
        if (!data.success) { container.innerHTML = '<p class="error">Error al cargar</p>'; return; }
        _kanbanData     = data.terminales;
        _kanbanArchivos = data.archivos || [];
        document.getElementById('kanban-total').textContent = data.total + ' terminales';
        container.classList.remove('loading');
        renderKanban();
    } catch (e) {
        container.innerHTML = '<p class="error">Error de conexión</p>';
    }
}

function renderKanban() {
    if (!_kanbanData) return;
    const container   = document.getElementById('lista-kanban');
    const filtroStock = document.getElementById('kanban-filtro-stock').value;
    const buscar      = (document.getElementById('kanban-buscar').value || '').trim().toLowerCase();
    const agrupar     = document.getElementById('kanban-agrupar').value;

    let lista = _kanbanData.filter(t => {
        if (buscar && !t.terminal.toLowerCase().includes(buscar)) return false;
        if (filtroStock === 'bajo') return t.stock_actual <= t.stock_minimo;
        if (filtroStock === 'ok')   return t.stock_actual > t.stock_minimo;
        return true;
    });

    const nBajo = _kanbanData.filter(t => t.stock_actual <= t.stock_minimo).length;
    const badgeEl = document.getElementById('kanban-stock-bajo');
    if (nBajo > 0) { badgeEl.textContent = '⚠ ' + nBajo + ' stock bajo'; badgeEl.style.display = ''; }
    else            { badgeEl.style.display = 'none'; }

    if (lista.length === 0) {
        container.innerHTML = '<div class="empty-state"><div class="empty-icon">📦</div><h4>Sin resultados</h4><p>No hay terminales que coincidan con los filtros.</p></div>';
        return;
    }

    // Columnas de archivos: solo los que aparecen en al menos un terminal del listado total (no filtrado),
    // para que las columnas no cambien al filtrar.
    const archivosActivos = _kanbanArchivos.filter(a =>
        _kanbanData.some(t => (t.detalle_archivos || []).some(d => d.nombre === a && d.cantidad > 0))
    );

    // Cabecera fija — sin columnas dinámicas de archivos
    const thead = `<thead><tr>
        <th>Terminal</th>
        <th>Máquina / Puesto</th>
        <th>Gaveta</th>
        <th>Tipo</th>
        <th class="th-num" style="color:var(--text);">Subtotal<br><span style="font-weight:400;font-size:0.67rem;opacity:.7;">clic = detalle</span></th>
        <th class="th-num">Stock<br><span style="font-weight:400;font-size:0.68rem;">actual</span></th>
        <th class="th-num">Stock<br><span style="font-weight:400;font-size:0.68rem;">mínimo</span></th>
        <th></th>
    </tr></thead>`;

    let tbodyHtml = '';

    if (agrupar === 'ninguno') {
        tbodyHtml = lista.map(t => _filaTabla(t)).join('');
    } else {
        const key = agrupar === 'maquina' ? 'maquina_nombre' : 'puesto_nombre';
        const grupos = {};
        lista.forEach(t => { const g = t[key] || '— Sin asignar'; (grupos[g] = grupos[g] || []).push(t); });
        tbodyHtml = Object.keys(grupos).sort().map(g =>
            `<tr class="ktr-group"><td colspan="8">▸ ${g} (${grupos[g].length})</td></tr>` +
            grupos[g].map(t => _filaTabla(t)).join('')
        ).join('');
    }

    container.innerHTML = `<div class="kanban-table-wrap"><table class="kanban-table">${thead}<tbody>${tbodyHtml}</tbody></table></div>`;
}

function _nombreCorto(nombre) {
    // Quitar sufijos de fecha/versión para que la cabecera sea compacta
    return nombre.replace(/_\d{8}(_v\d+)?$/i, '').replace(/_v\d+$/i, '');
}

function _filaTabla(t) {
    const esBajo  = t.stock_actual <= t.stock_minimo;
    const tipoMap = { 'MANUAL': ['manual','🤚 Manual'], 'AUTOMATICA': ['automatica','🤖 Auto'], 'SEMI-AUTOMATICA': ['semi','⚡ Semi'] };
    const [tipoCls, tipoLbl] = t.tipo_operacion && tipoMap[t.tipo_operacion] ? tipoMap[t.tipo_operacion] : ['none', '—'];

    let badgeCls = 'ok';
    if (t.stock_actual === 0)                   badgeCls = 'cero';
    else if (t.stock_actual <= t.stock_minimo)  badgeCls = 'bajo';

    const cod    = encodeURIComponent(t.terminal);
    const safeId = t.terminal.replace(/[^a-zA-Z0-9]/g, '_');
    const subtotal = t.subtotal || 0;

    return `<tr class="${esBajo ? 'ktr-alerta' : ''}" id="ktr-${safeId}">
        <td class="ktr-code">${t.terminal}</td>
        <td class="ktr-maq">
            <div class="ktr-maq-name">${t.maquina_nombre || '<span style="opacity:.4">—</span>'}</div>
            ${t.puesto_nombre ? `<div class="ktr-maq-puesto">${t.puesto_nombre}</div>` : ''}
        </td>
        <td><span class="ktr-gaveta${t.gaveta ? '' : ' empty'}">${t.gaveta || '—'}</span></td>
        <td><span class="ktr-tipo ${tipoCls}">${tipoLbl}</span></td>
        <td class="ktr-subtotal">
            <span class="ktr-subtotal-btn" onclick="ktrToggleDetalle('${safeId}', this)" title="Clic para ver desglose por archivo">
                ${subtotal}
                ${subtotal > 0 ? '<span class="ktr-expand-ico">▾</span>' : ''}
            </span>
        </td>
        <td><input class="ktr-input" type="number" min="0" value="${t.stock_actual}"
                   oninput="ktrChanged(this, '${safeId}')" title="Stock actual"></td>
        <td><input class="ktr-input" type="number" min="0" value="${t.stock_minimo}"
                   oninput="ktrChanged(this, '${safeId}')" title="Stock mínimo"></td>
        <td>
            <span class="ktr-badge ${badgeCls}" id="ktr-badge-${cod}">
                ${t.stock_actual === 0 ? '⚠ 0' : (esBajo ? '↓ bajo' : '✓ ok')}
            </span>
            <button class="ktr-save" id="ktr-save-${safeId}"
                    onclick="ktrGuardar('${t.terminal}', '${safeId}')">💾 Guardar</button>
        </td>
    </tr>
    <tr class="ktr-detalle" id="ktr-det-${safeId}" style="display:none;">
        <td colspan="8">
            <div class="ktr-detalle-inner">
                ${(t.detalle_archivos || []).map(d =>
                    `<span class="ktr-det-pill"><span class="ktr-det-archivo">${_nombreCorto(d.nombre)}</span><span class="ktr-det-qty">${d.cantidad}</span></span>`
                ).join('') || '<span style="color:var(--text-dim);font-size:.75rem;">Sin datos de archivos</span>'}
            </div>
        </td>
    </tr>`;
}

function ktrToggleDetalle(safeId, btn) {
    const row = document.getElementById('ktr-det-' + safeId);
    if (!row) return;
    const open = row.style.display !== 'none';
    row.style.display = open ? 'none' : '';
    const ico = btn.querySelector('.ktr-expand-ico');
    if (ico) ico.textContent = open ? '▾' : '▴';
}

function ktrChanged(input, safeId) {
    const btn = document.getElementById('ktr-save-' + safeId);
    if (btn) btn.classList.add('visible');
}

async function ktrGuardar(terminal, safeId) {
    const row         = document.getElementById('ktr-' + safeId);
    const inputs      = row.querySelectorAll('.ktr-input');
    const stockActual = parseInt(inputs[0].value) || 0;
    const stockMinimo = parseInt(inputs[1].value) || 0;
    const btn         = document.getElementById('ktr-save-' + safeId);
    btn.disabled = true; btn.textContent = '…';
    try {
        const resp = await fetch(`/api/terminal-stock/${encodeURIComponent(terminal)}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ stock_actual: stockActual, stock_minimo: stockMinimo })
        });
        const data = await resp.json();
        if (data.success) {
            const t = _kanbanData.find(x => x.terminal === terminal);
            if (t) { t.stock_actual = stockActual; t.stock_minimo = stockMinimo; }
            btn.classList.remove('visible');
            const esBajo  = stockActual <= stockMinimo;
            const cod     = encodeURIComponent(terminal);
            const badgeEl = document.getElementById('ktr-badge-' + cod);
            if (badgeEl) {
                badgeEl.className = 'ktr-badge ' + (stockActual === 0 ? 'cero' : esBajo ? 'bajo' : 'ok');
                badgeEl.textContent = stockActual === 0 ? '⚠ 0' : (esBajo ? '↓ bajo' : '✓ ok');
            }
            row.classList.toggle('ktr-alerta', esBajo);
        } else { alert('Error al guardar: ' + (data.message || '')); }
    } catch (e) { alert('Error de conexión'); }
    finally { btn.disabled = false; btn.textContent = '💾 Guardar'; }
}

function exportarExcelPedido() {
    window.location.href = '/api/kanban-terminales/export-excel';
}

async function sugerirStockAuto() {
    const nSinStock = (_kanbanData || []).filter(t => t.stock_actual === 0 && t.subtotal > 0).length;
    if (nSinStock === 0) {
        alert('Todos los terminales ya tienen stock definido.');
        return;
    }
    if (!confirm(`Se aplicará stock sugerido a ${nSinStock} terminales que actualmente tienen stock = 0.\n\nLas sugerencias se basan en el subtotal de crimps de cada terminal.\n\n¿Continuar?`)) return;

    const btn = document.getElementById('btn-sugerir-stock');
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = '⏳ Calculando...';
    try {
        const resp = await fetch('/api/kanban-terminales/sugerir-stock', { method: 'POST' });
        const data = await resp.json();
        if (data.success) {
            alert(`✅ Stock sugerido aplicado a ${data.actualizados} terminales.\n\nRecargando la tabla...`);
            await cargarKanban();
        } else {
            alert('Error: ' + (data.message || 'desconocido'));
        }
    } catch (e) {
        alert('Error de conexión');
    } finally {
        btn.disabled = false; btn.textContent = orig;
    }
}

// Llevarse el kanban a otro servidor: el stock y las gavetas se teclean a mano
// y solo viven en la BD, así que se exportan a un fichero y se importan allí.
function exportarDatosKanban() {
    window.location.href = '/api/kanban-terminales/export-datos';
}

async function importarDatosKanban(input) {
    const fichero = input.files && input.files[0];
    // Permite volver a elegir el mismo fichero si algo sale mal.
    input.value = '';
    if (!fichero) return;

    if (!confirm(`Se va a importar "${fichero.name}".\n\nLos terminales que vengan en el fichero SOBRESCRIBIRÁN el stock y la gaveta que tengan aquí.\nLos demás se quedan como están; no se borra nada.\n\n¿Continuar?`)) return;

    const cuerpo = new FormData();
    cuerpo.append('fichero', fichero);
    try {
        const resp = await fetch('/api/kanban-terminales/import-datos', { method: 'POST', body: cuerpo });
        const data = await resp.json();
        if (data.success) {
            const origen = data.exportado ? `\n\nExportado el ${data.exportado.replace('T', ' ')}.` : '';
            alert(`✅ Importado: ${data.stock} terminales con stock y ${data.gavetas} con gaveta.${origen}\n\nRecargando la tabla...`);
            await cargarKanban();
        } else {
            alert('No se ha podido importar:\n\n' + (data.message || 'error desconocido'));
        }
    } catch (e) {
        alert('Error de conexión al importar el fichero.');
    }
}
