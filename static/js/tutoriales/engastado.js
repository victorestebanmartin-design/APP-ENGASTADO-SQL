/* Tutorial guiado de Engastado (pantalla /v3). Motor: static/js/shared/tutorial.js.
 *
 * Recorre un carro de principio a fin: tarjeta, bono, máquina, terminal,
 * carro, paquetes y engastar. Los pasos «hazlo tú» esperan a que el operario
 * lo haga de verdad en la pantalla, así que en el modo práctica es trabajo
 * de mentira y fuera de él es trabajo real.
 *
 * Si cambias el recorrido de forma que el tutorial ya no cuadre, sube la
 * versión de 'engastado' en app/formacion.py: el informe de formación marcará
 * a quien lo hizo con la anterior.
 */
(function () {
    'use strict';
    if (!window.Tutorial) return;

    const abierto = sel => {
        const el = document.querySelector(sel);
        return !!el && !el.closest('.hidden') && el.getBoundingClientRect().width > 0;
    };
    const enDemo = () => !!document.getElementById('demo-cinta');

    Tutorial.registrar('engastado', {
        titulo: 'Engastado',
        paginas: ['/v3', '/login'],
        contexto: () => ({
            login_id: (typeof operarioLoginId !== 'undefined') ? operarioLoginId : null,
            operario: (typeof operarioActual !== 'undefined') ? operarioActual : null,
            puesto: (typeof puestoSeleccionado !== 'undefined' && puestoSeleccionado) ? puestoSeleccionado.nombre : null,
        }),
        despedida: 'Así se trabaja un carro entero: paquete a paquete hasta «Finalizar carro». ' +
                   'El avance se guarda solo, y otro puesto no puede coger los paquetes que tienes tú.',
        pasos: [
            {
                titulo: '👋 Vamos a engastar un carro',
                texto: 'Te voy a ir señalando cada cosa de la pantalla. En los pasos con 👆 lo haces tú ' +
                       'y el tutorial sigue solo.<br><br>' +
                       (enDemo()
                           ? 'Estás en <b>modo práctica</b>: lo que hagas aquí no cuenta para la producción.'
                           : '<b>Ojo:</b> no estás en modo práctica. Lo que hagas cuenta como trabajo de verdad.'),
            },
            {
                // En un PC de engastado se empieza aquí: al pasar la tarjeta la
                // pantalla salta a /v3 y el tutorial sigue en el paso siguiente.
                pagina: '/login',
                el: '.login-card',
                titulo: '🪪 Identifícate',
                texto: 'Lo primero es pasar tu tarjeta por el lector del puesto. Así todo lo que hagas queda a tu nombre, ' +
                       'y la pantalla entra sola en Engastado.' +
                       (enDemo() ? '<br><br>En práctica no hay lector: pulsa <b>👤 Pasar tarjeta</b> en la cinta amarilla de arriba.' : ''),
                hasta: () => false,   // se sale de esta pantalla al entrar
            },
            {
                si: () => abierto('#modal-operario'),
                el: '#modal-operario .modal-operario-card',
                titulo: '🪪 Identifícate',
                texto: 'Lo primero es pasar tu tarjeta por el lector del puesto. Así todo lo que hagas queda a tu nombre.' +
                       (enDemo() ? '<br><br>En práctica no hay lector: pulsa <b>👤 Pasar tarjeta</b> en la cinta amarilla de arriba.' : ''),
                cierra: '#modal-operario',
            },
            {
                el: '#modal-bono-metodo .modal-bono-opciones',
                titulo: '🎫 El bono de trabajo',
                texto: 'El bono es la hoja con los carros que te toca hacer. Puedes escanear su código con la pistola ' +
                       '(<b>Introducir código</b>) o elegirlo de la lista (<b>Bonos disponibles</b>).',
                opcional: true,
            },
            {
                el: '#modal-bono',
                titulo: '🎫 Carga un bono',
                texto: 'Ahora elige uno. Si usas la lista, verás los bonos activos con sus carros.',
                cierra: '#modal-bono',
                opcional: true,
            },
            {
                si: () => abierto('#modal-puesto'),
                el: '#modal-puesto-lista-contenido',
                titulo: '🏭 Tu puesto',
                texto: 'Elige el puesto donde estás trabajando. En la mayoría de PCs esto ya viene fijado y no sale.',
                cierra: '#modal-puesto',
            },
            {
                el: '#modal-maquina-lista-contenido',
                titulo: '🔧 La máquina',
                texto: 'Elige la máquina con la que vas a engastar. Junto a cada una ves cuánto trabajo tiene en este bono.<br><br>' +
                       'Si es una herramienta manual con etiqueta, te pedirá pasarla por el lector: así el report sabe qué máquina hizo el carro.',
                cierra: '#modal-maquina',
                opcional: true,
            },
            {
                si: () => abierto('#modal-regulacion'),
                el: '#modal-regulacion .modal-regulacion-card',
                titulo: '⚠️ Regulación',
                texto: 'Esta máquina lleva regulación. Si tiene PDF, ábrelo; marca la casilla cuando sepas que está bien regulada ' +
                       'y pulsa <b>Iniciar Engastado</b>.',
                cierra: '#modal-regulacion',
            },
            {
                el: '#modal-terminal-contenido',
                titulo: '🔌 El terminal',
                texto: 'Aquí están los terminales de esta máquina que lleva el bono. Elige el que vas a poner.<br><br>' +
                       'Si el puesto tiene <b>gavetas con luz</b>, se encenderá la del terminal elegido para que lo cojas de ahí.',
                cierra: '#modal-terminal',
                opcional: true,
            },
            {
                el: '#modal-carro-contenido',
                titulo: '🚗 El carro',
                texto: 'Elige el carro en el que vas a trabajar. Cada carro es una orden de producción.',
                cierra: '#modal-carro',
                opcional: true,
            },
            {
                el: '#modal-paquetes > div',
                titulo: '📦 Los paquetes',
                texto: 'Esta es la lista de paquetes de ese terminal en ese carro: el <b>número de etiqueta</b> grande, ' +
                       'cuántos cables y cuántos terminales lleva cada uno.<br><br>' +
                       'Si te falta alguno, <b>púlsalo</b>: se marca «No lo tengo» y quedará pendiente para después.',
            },
            {
                el: '#btn-confirmar-paquetes',
                titulo: '✅ Empezar',
                texto: 'Cuando tengas los paquetes en tu zona de trabajo, pulsa este botón (o Enter).',
                clic: true,
            },
            {
                el: '#engaste-scroll-body',
                titulo: '⚡ Engastar',
                texto: 'Ahora ves un paquete cada vez: arriba el carro y el terminal, en grande el número de la serie ' +
                       'y debajo sus cables con el color y la marca. Engasta todos los de este paquete.',
            },
            {
                el: '#footer-paquete',
                titulo: '🧰 Si algo no cuadra',
                texto: '<b>⤵️ Saltar</b>: lo dejas para el final del carro.<br>' +
                       '<b>🚫 No pongo terminal</b>: avisa de cables que no llevan este terminal (queda registrado).<br>' +
                       '<b>◀ Anterior</b>: vuelve al paquete de antes.',
            },
            {
                el: '[onclick^="avanzarPaquete"]',
                titulo: '▶ Siguiente paquete',
                texto: 'Cuando termines este paquete, pulsa aquí. El avance se guarda en el servidor cada vez.',
                clic: true,
            },
        ],
    });

    Tutorial.reanudar();
})();
