# Notas para trabajar en este repo

El README explica qué es la aplicación y cómo arrancarla. Esto es lo otro: las
trampas que ya han costado un rato de diagnóstico y conviene no repetir.

## El servidor puede ser Windows

En fábrica la app corre en un PC Windows (`run.bat`), no solo en PythonAnywhere.
Lo que en Linux es inofensivo, allí revienta.

**Todo `open()` de texto lleva `encoding='utf-8'`, al leer y al escribir.** Sin
él, Python usa la codificación del sistema: UTF-8 en Linux, cp1252 en Windows.
cp1252 no sabe escribir la flecha `→` que llevan los consejos de la UI ("Admin →
Operarios → Módulos permitidos"), así que guardar un evento con acentos o flechas
lanzaba `UnicodeEncodeError`. El síntoma en planta era engañoso: pasar una tarjeta
sin permisos devolvía "error interno del servidor" en vez del motivo real, y en
desarrollo funcionaba perfecto.

`tests/test_encoding_ficheros.py` recorre el código con `ast` y falla si aparece
un `open()` de texto sin `encoding`. Si salta, no lo silencies: añade el
`encoding='utf-8'`.

**Lo mismo vale para `print()`.** `run.bat` manda la salida a un fichero de log,
y sin consola Python usa cp1252 para stdout: un emoji en un mensaje de log
lanzaba `UnicodeEncodeError`. Y como `UnicodeEncodeError` hereda de
`ValueError`, se colaba por los `except ValueError` de la ruta y tumbaba la
petición: "Regenerar etiquetas" devolvía `'charmap' codec can't encode...` (y
dejaba la tabla vacía), y elegir un terminal en engastado no encontraba
paquetes porque el print de después de cargar el Excel reventaba.

Los arranques (`run_sql.py`, `wsgi.py`) llaman a `consola_utf8.forzar_utf8()` lo
primero de todo, y `run.bat` fija `PYTHONIOENCODING=utf-8`. Lo vigila
`tests/test_encoding_consola.py`. No metas nada por delante de esa llamada.

**Ningún `os.replace` a secas en `app/`.** En Windows lanza `PermissionError`
si en ese instante alguien tiene abierto el destino; se sustituye siempre con
`app.ficheros.reemplazar_con_reintento` (lo vigila `tests/test_ficheros.py`).

El reintento no salva un fichero que dejamos abierto nosotros. **`pd.ExcelFile`
va siempre en un `with`**: sin cerrar, el Excel sigue cogido hasta que pase el
recolector de basura, y revertir una propuesta justo después de subir un corte
devolvía 403 solo a veces (dependía de cuándo tocara recolectar).

## Regenerar es sustituir

Al rehacer datos derivados de un Excel (`_regenerar_etiquetas_archivo`), calcula
primero y borra después, en la misma transacción. Si se borra con `commit` y el
Excel falla luego, el archivo se queda sin etiquetas y engastado da el terminal
por completado sin enseñar un paquete: el operario no ve un error, ve trabajo
que ya no existe.

## Firmware de las placas ESP32

`esp32/` es MicroPython, no CPython: su `open()` **no** acepta `encoding` (por eso
esa carpeta está excluida del test de arriba).

Las placas se actualizan por OTA, y el servidor anuncia la versión leyendo
`FW_VERSION` de `esp32/micropython/lector_puesto.py` **del código desplegado**
(`app/routes/sistema.py:_rfid_firmware_version`). Así que al tocar el firmware:

1. Sube `FW_VERSION` (formato `AAAA-MM-DDx`), o las placas no verán nada nuevo.
2. Actualiza el servidor: mientras siga con el código viejo, sigue sirviendo el
   firmware viejo.
3. Comprueba en Admin → Lectores RFID que las placas han cogido la versión.

## El pick-to-light es opcional, y tiene que seguir siéndolo

La placa del lector RFID puede llevar además una tira WS2813 y expansores
MCP23017 que encienden la gaveta del terminal elegido (`esp32/lib/gavetas.py`,
`app/routes/pick_to_light.py`, esquema en `esp32/HARDWARE_PLACA_MASTER.md`).

La mayoría de los puestos no lo tienen, y los que lo tienen se quedan sin él en
cuanto se va la luz de la fuente de 5 V. Por eso:

- `gavetas.crear()` devuelve `None` si no encuentra expansores en el bus I2C, y
  `lector_puesto.py` se salta todo lo demás. Un mismo firmware para todas las
  placas.
- Los endpoints de `pick_to_light.py` responden **200 con `activo: False` y un
  motivo legible**, nunca 500: sin gaveta configurada, sin lector asignado o con
  la placa desenchufada, engastado tiene que llegar a los paquetes igual.
- La puerta de confirmación (`esperarRecogidaGaveta`, `static/js/v3/v3-gavetas.js`)
  siempre trae el botón «Continuar sin confirmar». Un microinterruptor roto no
  puede dejar a un operario sin trabajar.

**Bloques de entradas** (`bloques` dentro de `ptl_micros`, editor en
`static/js/admin-ptl-bloques.js`): un bloque por MCP23017. Lo fija la
**dirección** (0x20 = master, 0x21 = slave 1…), no el orden en que conteste
el bus. Cada bloque es la lista de entradas en el orden de sus LEDs, y una
entrada deshabilitada no tiene LED. Entrada `0` = LED **sin sensor**: existe y
conserva su número, pero no se lee (micro roto o sin montar). Quitar el sensor
de un LED no renumera nada; el nº de LEDs del bloque solo cambia a propósito. Toda la lógica de la placa sigue hablando
en número de LED: la traducción está solo en `_entradas`/`_leer_micros`.
Los terminales van por número de LED y cambiar los bloques no los mueve.
Si alguno cambia de bloque o de posición, se avisa (409) y se confirma.
Lista vacía = lectura de siempre (16 por expansor).
La polaridad (`invertidos`) es del micro, no del LED: al cambiar los bloques
se va con su entrada (`_invertidos_reubicar`). El asistente «Aprender» la
graba por entrada (`logica`: qué lee con la gaveta dentro), LED a LED.

Al tocar `esp32/lib/*.py` acuérdate de subir `FW_VERSION` en
`esp32/micropython/lector_puesto.py`:
esa carpeta entra entera en el manifiesto OTA, pero la placa solo se actualiza
si la versión cambia.

## Matrícula y RFID de las máquinas: no es pick-to-light

Cada máquina puede tener matrícula y etiqueta RFID (`app/routes/maquinas_rfid.py`,
`static/js/v3/v3-maquina-rfid.js`) para que el report diga qué máquina hizo cada
carro. Funciona sin PTL y sin firmware nuevo: la etiqueta llega a la misma entrada
que una tarjeta de operario (`api_engastado_v3_entrada`), que la apunta para el
puesto y no crea login.

- **Solo se pide pasarla si** es manual, tiene etiqueta y el puesto tiene lector
  vivo. Las manuales son móviles: pasar una en la lista la elige aunque sea de
  otro puesto.
- **Se pasa una sola vez, con o sin PTL:** la comprueba `identificarMaquina`. La
  gaveta solo pone la luz (`rfid_aparte` en `/api/pick-to-light/encender`): si la
  placa quedara en modo verificar, se quedaría con la lectura. Solo pide etiqueta
  por su cuenta si está únicamente en el canal, sin registrar en la máquina.
- **La etiqueta no bloquea:** «Continuar sin confirmar» sigue adelante, y el report
  lo dice.
- **El report guarda copias** (`carros_registro`: `maquina_nombre`,
  `maquina_matricula`, `maquina_origen`). Un registro antiguo sale con «—»: no
  deduzcas la máquina de la asignación actual de terminales, sería inventárselo.
- **Una etiqueta es de una sola cosa:** operario o máquina, en ambos sentidos. Sí
  puede coincidir con la de su canal de PTL: es la misma pegatina física.
- **El PTL la hereda:** se registra una vez, en la máquina. Al asignar la
  herramienta a un canal vacío se copia a su `uid_rfid` (el enlace es por nombre,
  como en `verificarMaquinaPtl`), y cambiarla o quitarla en la máquina actualiza
  ese canal. Una etiqueta distinta puesta a mano en el canal no se pisa.
  Y al revés: la etiqueta que se pone a mano en el canal de una herramienta
  (caja 1) sube a su máquina si esta no tiene ninguna, y al arrancar se repasan
  los canales que ya estaban así. Nunca pisa la de una máquina ni se queda la de
  un operario u otra máquina.
- **La inspección sí bloquea** (`app/inspeccion.py`). Se guarda el mes de la
  etiqueta (`AAAA-MM`) y vale ese mes entero. Cuando quedan 2 meses o menos,
  contando el actual, avisa cada vez que se elige la máquina; caducada, `datos_trabajo_v3` responde 409 con
  `inspeccion_caducada` y no hay botón para saltárselo: se levanta anotando la
  fecha nueva en la ficha. Sin fecha (NULL) ni avisa ni bloquea, para que desplegar
  no pare la planta. Guardar progreso no se bloquea: el trabajo hecho no se pierde.
- **Enviada a calibración** (`app/calibracion.py`, botón del aviso, y también
  en Admin → Máquinas con `desde: 'admin'`, que firma el administrador): sin
  sustituta bloquea igual que caducada. La sustituta es de otra nave y no lleva
  NFC: matrícula siempre `PREFIJO_SUSTITUTA` + número, se confirma en pantalla
  cada vez y el report guarda su matrícula con `maquina_origen='sustituta'`
  (lo decide el servidor, no la pantalla). Caduca con su propio mes.
  La original vuelve pasando por el lector **de su puesto**: si ese contesta, el
  servidor rechaza cualquier otro (409). Solo si no contesta se elige otro, y
  cuenta la lectura posterior a empezar la espera (`since`) y de menos de
  `SEGUNDOS_LECTURA_DEVOLUCION`: una lectura de otro operario en otro puesto, o
  de antes, no puede devolverla. Sin lector, supervisor (`ensayos_supervisor`,
  usuario y clave). Siempre con el mes nuevo, que se pide antes de leer. `maquinas_calibracion` solo admite
  inserciones; `maquinas.calibracion_envio_id` apunta al envío abierto. Cambiar
  de herramienta mete una `regulacion` con motivo `cambio_herramienta` en
  `ensayos_traccion`: hay que volver a ensayar.

## Version de la app: `VERSION`, semver, la sube el asistente

El fichero `VERSION` en la raíz (`X.Y.Z`) es la versión que se ve en la
insignia discreta de cada pantalla (`templates/_version_badge.html`, via
`{{ version_app }}` — `app/version.py` lo lee y lo inyecta en toda plantilla
por `app/__init__.py`) y en Admin → Sistema al comprobar actualizaciones
(`app/routes/sistema.py:api_comprobar_actualizaciones`).

El usuario no la toca a mano: **si eres el asistente (Claude Code, GitHub
Copilot, o cualquier otro) y vas a hacer commit de un cambio que se suba a
`main`, sube tú `VERSION` como parte de ese commit**, sin preguntar. El
tamaño del salto es criterio tuyo, según lo que pese el cambio:

- Patch (`1.5.3` → `1.5.4`): un cambio normal, un fix.
- Minor (`1.5.4` → `1.6.0`): algo gordo — una función nueva, un flujo que
  cambia.
- Major (`1.6.0` → `2.0.0`): algo gordísimo — cambia cómo se usa la app o
  rompe compatibilidad con lo anterior.

No la bajes ni la dejes igual "por si acaso": cada commit a `main` que
cambie código de la app sube el número, aunque sea un patch. La insignia de
las pantallas solo sirve si sube: es lo que le permite a cualquiera, con un
vistazo, confirmar que ese puesto está en lo último (y notar si no lo está).
No apliques esto a cambios que no vayan a `main` (ramas de prueba, WIP local).

**Al subir `VERSION`, añade su entrada arriba del todo en `CAMBIOS.md`**
(`## X.Y.Z - AAAA-MM-DD` y una línea `- ` por cambio). Es lo que sale al pulsar
la insignia, así que va en palabras de planta: qué cambia para quien usa la
app, no cómo está hecho. `tests/test_historial_cambios.py` falla si la versión
de `VERSION` no es la primera del historial.

## Rechazos de tarjeta: el mensaje es parte del arreglo

El operario que pasa la tarjeta no puede hacer nada con un "error interno". Cada
rechazo (`_rechazo` en `app/routes/operarios.py`) guarda **motivo** (qué ha
pasado) y **consejo** (qué hacer), y las dos pantallas que los pintan
(`templates/login_operario.html` y `static/js/v3/v3-rfid-entrada.js`) muestran
ambos. Un rechazo sin consejo deja al operario parado delante del lector.

En el firmware, cualquier **4xx** es una decisión del servidor sobre esa tarjeta
→ pitido de rechazo con su motivo. El error técnico (tres pitidos) queda solo
para 5xx o sin respuesta.

## Ensayos de tracción: aquí bloquear es el objetivo

Viven en el módulo **Calidad** (`/calidad`, permiso `calidad`), junto al report
de trazabilidad que antes estaba en Admin: `templates/calidad.html`, con
`static/js/ensayos.js` y `static/js/calidad-report.js` (este reutiliza `esc` y
`api` del primero, así que va cargado después).

`app/ensayos.py` decide si una matriz necesita ensayo antes de engastar; el
modal está en `static/js/v3/v3-ensayos.js`. Al revés que el pick-to-light:

- **No hay «Continuar sin confirmar».** Un NOK solo lo levanta un supervisor
  (permiso `ensayos_supervisor`) con su tarjeta o su clave.
- **El bloqueo lo pone el servidor** (`datos_trabajo_v3` responde 409 con
  `ensayo_requerido`); el modal es la cara amable, no la protección.
- **`ensayos_traccion` solo admite inserciones** (triggers). Nada de UPDATE ni
  DELETE "para arreglar un dato": se corrige añadiendo otro registro. Guarda
  copiados nombres y fuerza exigida a propósito, para auditorías.
- **La probeta es un cable aparte**, de la sección configurada en Fuerzas
  mínimas (`secciones_probeta`: la del terminal, si no la genérica), nunca la
  «Sección» del Excel de la orden (puede ser una manguera, `3X0,5+P`). Sin
  ninguna configurada no hay ensayo posible: avisa (`sin_probeta`) y deja seguir.
- **`maquinas.ensayo_frecuencia` NULL = sin ensayo.** Es el valor por defecto
  para que desplegar no pare la planta; no lo cambies por uno "sugerido".
- La tarjeta del supervisor reutiliza la captura armada de
  `operario_tag_capturas` (`tipo='supervisor_ensayo'`). Quien arme una captura
  ahí tiene que fijar `tipo` y `ref` también en el `ON CONFLICT`, o hereda los
  de la anterior.

## Devolver a la caja: lo completo no vuelve al carro

Al devolver cada grupo (`pedirDevolucion`, `static/js/v3/v3-paquetes-modal.js`)
el PC llama a `/api/bonos/<bono>/devolucion` (`app/caja_carro.py`): apunta en el
progreso del bono los bultos que ese terminal acaba de hacer
(`paquetes_hechos_por_carro`) y dice cuáles ya tienen **todos** sus terminales,
de cualquier puesto. Esos van a la caja de debajo del carro.

- **Apuntar y decidir van bajo el mismo candado**: de dos puestos que acaban el
  mismo paquete, el segundo ya ve al primero. Sin el apunte por grupo el
  servidor solo sabría de carros enteros y casi nunca acertaría.
- Los terminales de un bulto salen del Excel entero (todos sus cables, los dos
  lados, sin los `*`), no de lo que ve un terminal: una serie o una agrupación
  manual llevan cables que ese terminal no toca. Sin máquina, pelados e
  ignorados no cuentan (`_terminales_trabajables`).
- **Es una indicación, nunca bloquea.** Cualquier duda o fallo = al carro, como
  antes. Con reparto en varias cajas, o con observación de embalaje en el
  paquete, también al carro.
- La pantalla del carro recibe `caja: true` por paquete; la ESP32-P4 no tiene
  OTA, así que hasta flashearla lo ignora y lo pinta como siempre.

## Series en mazo: el número impreso no es `sub_numero`

La cortadora no sabe de series: corta por sección y elemento, y cada cable sale
en el paquete de su (cable, elemento) con la etiqueta antigua del cortador. La
serie se monta después, en el reetiquetado de Manguitos, sacando sus marcas de
esos paquetes (`mazos_de_serie`, `app/colisiones_etiquetas.py`). Por eso la
serie lleva una sola etiqueta y no una sub-etiqueta por cable.

- La BD sigue teniendo una fila por cable + elemento (engastado, embalaje y el
  report la necesitan). Lo impreso es `sub_etiqueta`: 0 = bajo la de la serie,
  k = la de su sección (solo si la serie mezcla secciones), NULL = etiqueta
  generada antes del cambio, que se imprime con `sub_numero` como siempre. No
  rellenes las NULL "para unificar": esas hojas ya están pegadas en planta.
- Para enseñar un número de etiqueta usa `etiqueta_de`/`sub_impreso` (o
  `COALESCE(sub_etiqueta, sub_numero)` en SQL), nunca `sub_numero` a pelo.

## Embalaje: el reparto es del código de corte, no de la orden

Botón EMBALAJE de engastado (`app/embalaje.py`, `app/routes/embalaje.py`,
`static/js/v3/v3-embalaje.js`). Reglas que decidió planta:

- **Un paquete es una etiqueta de primer nivel** de `etiquetas_elementos`
  (`sub_numero = 0`): los sueltos y cada serie entera como un bulto. La clave
  es `cod_cable|elemento`, estable entre órdenes del mismo corte.
- **Orden lista = todas sus máquinas han acabado ese carro**, con el mismo
  número de carro que engastado y el report (`numeracion_carros`). Los
  terminales sin máquina no cuentan, como en `_bono_finalizado`. Con
  `carros_con_pendientes` en ese carro hace falta supervisor
  (`ensayos_supervisor`, el mismo que en ensayos).
- **El reparto se guarda por `codigo_corte`** y la siguiente orden lo hereda.
  Rehacerlo pide supervisor y deja el anterior con `activo = 0`, no se borra.
  Completarlo con paquetes nuevos del Excel no pide supervisor. Si la cantidad
  no coincide, se avisa y se deja elegir.
- **Los carteles se imprimen antes de embalar**; el guiado no bloquea paquete a
  paquete. Cada impresión queda en `embalajes` con datos copiados.
- **Observaciones y nombres de caja van aparte del reparto**, también por
  `codigo_corte` (`embalaje_observaciones`, `embalaje_cajas_nombres`):
  rehacer el reparto no los borra. Ponerlos o cambiarlos sí pide supervisor
  (lo decidió planta: son instrucciones para quien embala) y queda apuntado
  quién. El nombre se añade a «CAJA n de N», no lo sustituye.
- **El cartel es una hoja A4 apaisada por caja.** Cabecera y datos tienen alto
  fijo y `_REJILLA_ALTO_MM` cuenta con él: si tocas la cabecera, rehaz la
  cuenta. Las etiquetas se encogen para caber pero nunca pasan del tamaño
  real (`_ESCALA_MAX`), y las observaciones iguales van en una sola línea.
- La tarjeta del operario es otra captura armada (`tipo='operario_embalaje'`);
  la del supervisor reutiliza `supervisor_ensayo` con `ref='embalaje:<orden>'`.
  La autorización vale 15 minutos en la sesión del navegador.

## Tests

```bash
python -m pytest                             # la suite entera, en paralelo: ~1 min
python -m pytest tests/test_auth.py -n 0     # un fichero suelto, sin paralelo
```

Mientras trabajas en un cambio, pasa solo los ficheros de test de lo que tocas;
la suite entera, una vez, antes del commit. `pytest.ini` lleva `-n auto`
(pytest-xdist, en `requirements-dev.txt`): reparte los tests entre los núcleos
del PC. Con `-n 0` va en un solo proceso, que arranca antes para pocos tests y
es lo que hace falta para depurar con `pdb` o ver los `print`.

Para que siga siendo rápida:

- **Ningún test espera de verdad ni toca hardware.** Dos tests de flasheo
  lanzaban `mpremote` contra COM5 y agotaban los reintentos: 35 s cada uno (y
  con una placa enchufada en ese puerto la habrían flasheado). Si una ruta
  duerme o llama a `subprocess`, el test lo sustituye con `monkeypatch`; las
  pausas del código van en una constante del módulo (`_PIN_PAUSA_FALLO_SEG`,
  `ESPERA_APAGADO_S`) para poder bajarlas desde el test.
- **Nada compartido entre tests fuera de `tmp_path`.** Corren en varios procesos
  a la vez: un fichero en `data/` del repo o un puerto fijo los haría chocar.
- `python -m pytest --durations=15 -n 0` enseña los más lentos si vuelve a
  engordar.

Cada test recibe su propia BD SQLite temporal (ver `tests/conftest.py`); nunca
se toca `data/engastado.db`. La BD no se crea desde cero cada vez: se copia de
una plantilla ya migrada que se hace una vez por proceso desde
`schema_sqlite.sql`.

Como red de seguridad, `sin_placas_de_verdad` (autouse, en `conftest.py`) hace
que `mpremote`, `esptool` y el puerto serie respondan en todos los tests como
si no hubiera nada enchufado: un test nuevo que olvide el `monkeypatch` ya no
puede flashear ni borrar la placa que haya en ese puerto. Para simular una
placa que contesta, parchea `subprocess.run` en el propio test.

Los operarios y sus tarjetas solo se dan de alta con sesión de administración:
en un test, `admin_de(client)` da un cliente admin sobre la misma app sin
convertir en admin al cliente que hace de operario.

## El PC servidor no puede dormirse

En fábrica la app corre en un PC de oficina, y un PC de oficina se suspende
solo a los pocos minutos sin teclado ni ratón — que es exactamente lo que hace
el servidor: nadie lo toca. Suspendido no va lento, está parado: se apaga la
tarjeta de red y el puerto 5001 deja de existir. Los puestos ven «no se puede
acceder a este sitio», las placas se quedan sin respuesta (pitido de error
técnico) y en los logs de la app no hay ningún error, hay un hueco. Mover el
ratón del servidor lo arregla, así que parece cosa de la red.

`mantener_despierto.py` se lo pide a Windows al arrancar
(`SetThreadExecutionState`, sin permisos de administrador) y `run_sql.py` lo
llama antes de `serve()`. Dos detalles que no se pueden tocar:

- **Desde el hilo principal.** Windows guarda la petición por hilo y la olvida
  cuando ese hilo termina; el principal es el que se queda dentro de `serve()`.
  Lo vigila `tests/test_mantener_despierto.py`.
- **Sin `ES_DISPLAY_REQUIRED`.** La pantalla puede apagarse: eso no para el
  servidor.

El log de arranque deja escrito si llegó a aplicarse (`Suspension del PC:
evitada / SIN evitar`). El plan de energía de Windows se configura además a
mano, como refuerzo: ver `INSTRUCCIONES_IT.md`.

## El progreso del bono es un fichero, y se guarda de verdad o se avisa

`data/progreso_bono_<nombre>.json` es el avance del bono **y** el report de
trazabilidad; no está en la base de datos. Tres cosas que ya han fallado:

- **En el JS, todo guardado pasa por `guardarProgresoBono`**
  (`static/js/v3/v3-estado.js`), que mira la respuesta y reintenta. Un `fetch`
  a secas enseñaba «✅ Carro completado» aunque el servidor diera 500. Lo vigila
  `tests/test_revision_fiabilidad.py`.
- **Leerlo, con `leer_progreso`** (`app/routes/progreso.py`): en Windows no se
  puede sustituir un fichero que otro hilo tiene abierto. El escritor además
  reintenta (`reemplazar_con_reintento`, en `app/ficheros.py`). Los Excel de
  corte se sustituyen con la misma función: un `os.replace` a secas sobre un
  fichero que alguien lee es un error intermitente en planta.
- **Borrar un bono lo aparta** a `data/progreso_bonos_borrados/`, no lo tira, y
  las órdenes ya completadas se quedan completadas.

`/api/bonos` solo calcula «finalizado» para los bonos activos: hacerlo con todo
el histórico en cada sondeo de Visualización tardaba decenas de segundos.

Las sesiones de bloqueo (`sesiones_trabajo`) caducan si el puesto deja de latir
(`/api/sesion/latido`, cada minuto; 10 minutos de margen).

## Copia automática: el servidor siempre, el disco externo además

`app/backup_auto.py` copia cada `AUTO_BACKUP_HORAS` en `data/backups_auto` y,
si hay carpeta de disco externo (Admin → Sistema, o `AUTO_BACKUP_DESTINO` en el
`.env`), hace otra copia completa allí. Cada copia se verifica
(`integrity_check`) y el resultado se ve en Admin (`backup_auto_estado.json`).

- **La copia del servidor no depende del disco externo.** Disco desenchufado,
  de otra letra o que falla a mitad: se avisa en Admin y la del servidor se
  hace igual. Nada de esto puede tumbar el servidor ni parar la planta.
- **La carpeta externa no se crea sola.** Si no existe es que el disco no está;
  crearla repartiría las copias por otro disco sin que nadie lo sepa.
- Lo que no vive en la BD (progreso de bonos, `cortes`, `maquinas_pdf`,
  `manguitos`) va en la copia: sin ello restaurar no devuelve la planta a como
  estaba. Si añades otra carpeta de datos a `data/`, añádela a `_CARPETAS`.

## Copia anonimizada en PythonAnywhere: planta envía, PAW recibe

`app/espejo_paw.py`: cada `ESPEJO_PAW_MINUTOS` (15; 0 = nunca) el servidor de
planta manda a PAW sus datos (BD, progreso de bonos, Excel, PDF, manguitos)
para consultas y demostraciones. Arranca desde `run_sql.py`, como
`backup_auto`: no corre en tests ni en `wsgi.py`.

- **Anonimizar es la condición, no un extra.** Cada operario pasa a «Operario
  <nº empleado>» (sin número, «Operario ID <4 primeros del id>») en su ficha
  y en todas las copias del nombre (`COLUMNAS_NOMBRE`, y en texto libre tal
  cual, en MAYÚSCULAS y palabra a palabra); tarjetas y claves fuera (salvo el hash de la clave
  de los administradores, ver «Buzón de PAW»); después
  `VACUUM`. Si añades una columna que guarde copiado un nombre, va a
  `COLUMNAS_NOMBRE`. Lo vigila `tests/test_espejo_paw.py`, que busca los
  nombres en bruto en todo el ZIP.
- **Se anonimiza la copia, nunca la BD de planta.** Los triggers (los de
  `ensayos_traccion`, solo inserciones) se quitan en la copia mientras tanto
  y se vuelven a crear tal cual.
- **Solo recibe quien tiene `ESPEJO_RECEPTOR=1`** (el `.env` de PAW). Planta
  tiene el mismo `DEPLOY_SECRET`: sin esa marca, `/api/internal/espejo-recibir`
  responde 403 aunque el token valga.
- PAW carga con `ConfigManager.importar_db(guardar_respaldo=False,
  preparar_db=_apply_migrations)`: la misma sustitución segura que Admin, sin
  dejar un ZIP por copia en su disco, y migrando si planta va por detrás.
- Como la copia al disco externo: sin internet o con PAW caído se avisa en
  Admin → Datos y copias y nada más. Solo se manda si ha cambiado algo.
- Lo que se cambie en PAW se pierde en la copia siguiente: allí no se trabaja.
  **Única excepción: aprobar o rechazar propuestas de engastado**, que van por
  el buzón (`app/buzon_paw.py`).
- **El avance de los bonos va aparte y más a menudo** (`ESPEJO_PAW_PROGRESO_SEGUNDOS`,
  60; ruta `/api/internal/espejo-progreso`): solo los `progreso_bono_*.json` que
  han cambiado, mirando antes su fecha. Se leen con el candado de su bono
  (`_obtener_lock_progreso`): en Windows, tener el fichero abierto cuando la
  app lo sustituye le hace reintentar el guardado. Completa y avance van en
  el mismo hilo y bajo `_RONDA`: una copia completa más vieja no puede llegar
  después de un avance más nuevo y pisarlo.

## Buzón de PAW: la única vuelta de PAW a planta

En PAW el administrador entra con **su usuario y su contraseña de planta**: la
copia conserva `clave_personal_hash` solo de quien tiene el módulo `admin`
(`_es_admin` en `anonimizar_db`; el resto, sin clave). «Aprobar/Rechazar» una
propuesta de engastado no toca nada allí: apunta la decisión, con el id del
operario, en `data/buzon_paw.json` (no viaja en la copia, así que la copia no
lo borra). El PIN solo de PAW no basta para aprobar.
Planta pregunta a PAW cada `BUZON_PAW_SEGUNDOS` (60), vuelve a mirar que ese
operario siga teniendo `admin` y aplica con `resolver_engastado`, la misma
función que el botón de Admin. Contesta el resultado y adelanta la copia.

- **Planta llama, PAW no.** Planta no abre puertos; si no hay internet, las
  decisiones esperan en PAW.
- El comentario queda como «Desde PythonAnywhere: …», con el nombre real de
  planta como responsable.
- **Idempotente por id** (`buzon_paw_aplicadas.json` en planta): si se pierde
  la respuesta, repetir no aplica dos veces.
- Revertir no se hace desde PAW. Mangueras, de momento, tampoco.
- Al revés, crear o resolver una propuesta en planta llama a
  `espejo_paw.adelantar()`: la copia completa sale a los ~20 s y no a los
  15 min, para que PAW no siga enseñando pendiente lo ya resuelto.
- Lo vigila `tests/test_buzon_paw.py`.

## PAW es privada: solo la Visualización sin acceso

`app/acceso_paw.py` pone una puerta (`before_request`) que solo actúa con
`ESPEJO_RECEPTOR` (y `ACCESO_PAW` no a 0). Sin acceso vivo, cualquier ruta
manda a `/acceso` (o 401 con `acceso_requerido` en la API).

- **Abierto:** la Visualización y lo que lee (GET de `/api/bonos*` y
  `/api/excel/*`), `/static`, `/acceso*`, `/api/internal/*` (con su token),
  `/admin/login` y `/admin/pin`. Si la Visualización empieza a leer otra ruta,
  añádela a `es_publica` o en PAW saldrá vacía.
- **Entra** quien tenga sesión de Administración o la cookie de un acceso
  vivo. Un acceso sale de una **solicitud** aprobada (el navegador que la pidió
  entra solo, sin código) o de un **código** creado en Admin. Siempre caduca
  (`DURACIONES`) y se puede retirar.
- **Se contesta en los dos sitios:** Admin → Accesos a PAW. En planta, la
  pantalla pasa cada petición a PAW por `/api/internal/acceso-paw` (token), y
  firma como «Admin de planta»: a PAW no viaja ningún nombre real. El contador
  de planta llega con la ronda del buzón (`solicitudes_acceso`).
- Los secretos se guardan solo como sha256 (son aleatorios, no claves de
  personas) en `data/acceso_paw.json`, que no viaja en la copia. En el modo
  práctica se usa el de `DATA_DIR_REAL`.
- Lo vigila `tests/test_acceso_paw.py`.

## Órdenes con el número repetido

El bono se monta por **número** de orden, así que dos órdenes con el mismo
acaban las dos dentro. Crear ya lo impide (409). Las que quedaron de antes las
limpia `app/ordenes_duplicadas.py` en cada arranque, y solo las copias vacías:
pendientes, sin bono ni carro y sin nada colgando, con el mismo código de corte
que la que se queda. Antes guarda `data/engastado_backup_antes_duplicadas_*.db`.
Las que tienen trabajo hecho solo se avisan en el log: no amplíes el criterio
para "terminar de limpiar", elegir cuál vale es cosa de una persona.

## Dos operarios en el mismo PC: una ventana de engastado cada uno

Se usa en planta: dos ventanas lado a lado en el PC del puesto, una máquina por
operario, a veces el mismo bono. El servidor lo trata como dos PCs (bloqueo de
paquetes por sesión de máquina, progreso por terminal, pantalla del carro por
operario). Lo que es del **navegador** y no de la ventana lo reparte
`static/js/v3/v3-ventanas.js` (BroadcastChannel entre ventanas):

- **La sesión de Flask es una para todas las ventanas.** La segunda ventana no
  la hereda si otra ya trabaja con ese login: pide la tarjeta de su operario
  (sin lista manual) y no la adopta en la sesión. Antes entraba sola como el
  primero y el report le apuntaba a él el trabajo de los dos.
- **Salir cierra solo lo de esa ventana** (`solo_esta_ventana` en
  `/api/sesion/operario/salir`); la sesión del navegador, solo si es su login.
- **Una máquina, en una sola ventana.** La segunda le quitaría la sesión de
  bloqueo (`crear_sesion` libera las de la misma máquina). La máquina es de la
  ventana desde que la elige hasta que vuelve a abrir la lista.
- **El lector es del puesto:** una etiqueta de máquina que tiene o espera la
  otra ventana se ignora. El servidor guarda las últimas lecturas del puesto
  (`recientes`), no solo la última, y entrega cada una a su turno.
- **El pick-to-light es una orden por puesto:** lo usa una ventana a la vez; la
  otra trabaja ese terminal sin luz y no apaga la de la primera.
- Lo ya confirmado por una ventana no se lo quita otra; dos reclamos a la vez
  se desempatan igual vistos desde las dos. Lo vigila
  `tests/test_dos_ventanas.py`, que lo prueba también en Edge si lo hay.

Cualquier dato nuevo que dependa de "quién es este navegador" (`session`) tiene
que mirar esto: en V3 el operario es el de la ventana (`operarioActual`), que es
lo que se manda en cada guardado.

## Puestos versátiles: un puesto de engastado que hace de manguitos

El botón ⇄ de `templates/login_operario.html` (`/api/puesto/pc/modo`) cambia
`puestos.modo` entre NULL (engastado) y `manguitos_mangueras`. Sin PIN y
persistente: lo decidió planta. No se cambia con un login activo en el puesto.

- **El modo vive en la BD, no en el navegador**: `_pc_identidad` y
  `_destino_del_lector` lo leen los dos (`modo_del_puesto`), así PC y lector
  coinciden.
- **El puesto conserva su `puesto_id` en modo manguitos**, y el login del
  lector se crea con `puesto_id` + `modulo='manguitos_mangueras'`. Por eso el
  sondeo por `?modulo=` (PCs dedicados a manguitos) ignora los logins y avisos
  con puesto: si no, otro PC de manguitos adoptaría el login de MECATRACTION.

## Modo práctica y tutoriales: la copia no puede salirse de la copia

El botón «?» de cada pantalla (`templates/_ayuda_demo.html`, incluido desde
`_version_badge.html`) abre el tutorial guiado de esa pantalla y deja entrar en
el **modo práctica**: la misma app sobre una copia de la planta en
`data/demo/copia_*/` (`app/demo.py`). Se usa para formar operarios y para
enseñar la app a clientes.

- **Dos apps en el mismo proceso y puerto.** `Despachador` manda a la gemela
  las peticiones con la cookie `modo_demo`; las placas no llevan cookies y van
  siempre a la de verdad. Por eso **el proxy `db` sigue a `current_app`**
  (`app/routes/base.py`) y la gemela no toca `set_db`: un `db` capturado a
  mano, o un estado global por nombre de bono/puesto, mezclaría las dos.
- **`repositories.init_db` no puede cerrar la BD global**: cada app cierra
  sus propias sesiones (`propia`). Cuando el teardown usaba la global, al crear
  la gemela la real dejó de devolver conexiones y en un minuto se colgó todo
  (placas y puestos incluidos). Lo vigila `tests/test_demo.py`.
- **Desde un equipo que no es puesto** (el servidor, un portátil) se elige de
  qué puesto hacer: cookie `demo_puesto`, que solo lee `_pc_identidad` en la
  copia. Nunca las cookies del PC: esas las lee también la app de verdad.
- **Nada que actúe fuera de la copia** (apagar, actualizar, flashear,
  backups, importar, imprimir) funciona en la gemela: `_BLOQUEADAS` en
  `app/demo.py` e `impresion_planchas`. Una ruta nueva de ese tipo va a esa
  lista.
- **La formación es de verdad**: `formacion_registros` se escribe siempre en
  la BD real (`FORMACION_DB_PATH`). El nombre se guarda copiado.
- En práctica no hay lector: «👤 Pasar tarjeta» entra por la misma ruta que la
  placa (`api_engastado_v3_entrada`), con un lector de mentira en la copia.
- Los pasos de cada tutorial están en `static/js/tutoriales/<id>.js` y su
  versión en `app/formacion.py:TUTORIALES`. **Si cambias una pantalla de forma
  que su tutorial ya no cuadra, arréglalo y sube su versión**: el informe
  (Admin → Operarios → Formación) marca «versión anterior» a quien lo hizo antes.

