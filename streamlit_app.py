"""Radar de cobertura — prototipo de la lógica y del tablero del dueño.

Sirve para probar dos cosas antes del piloto:
1. Si el radar (negocios donde falta tu producto, ordenados) recomienda bien.
2. Si el tablero del dueño (clientes, alertas y vendedores) se entiende.
"""
from __future__ import annotations

from datetime import date, timedelta

import altair as alt
import pandas as pd
import pydeck as pdk
import requests
import streamlit as st

import logica as lg

AZUL = "#257de0"     # clientes actuales
NARANJA = "#f47230"  # prospectos recomendados
GRIS = "#9c9c9c"     # resto de negocios sin cubrir

st.set_page_config(page_title="Radar de cobertura", page_icon="📍", layout="wide")


# --------------------------------------------------------------------------
# Carga de datos (con caché)
# --------------------------------------------------------------------------

@st.cache_data(ttl=7 * 24 * 3600, show_spinner="Descargando el directorio del INEGI…")
def descargar_denue(cve_ent: str) -> pd.DataFrame:
    partes, errores = [], []
    for url in lg.urls_denue(cve_ent):
        try:
            r = requests.get(url, timeout=120, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200 and r.content[:2] == b"PK":
                partes.append(lg.leer_denue(r.content, url))
                if url.endswith(f"denue_{cve_ent}_csv.zip"):
                    break  # el estado viene en un solo archivo
            else:
                errores.append(f"{url} → respuesta {r.status_code}")
        except Exception as e:  # red caída, zip dañado, etc.
            errores.append(f"{url} → {type(e).__name__}")
    if not partes:
        raise RuntimeError("; ".join(errores) or "sin respuesta")
    return pd.concat(partes, ignore_index=True)


@st.cache_data(show_spinner="Leyendo el archivo del DENUE…")
def leer_denue_subido(contenido: bytes, nombre: str) -> pd.DataFrame:
    return lg.leer_denue(contenido, nombre)


@st.cache_data(show_spinner=False)
def datos_demo(hoy: date):
    denue = lg.demo_denue()
    pedidos, alias = lg.demo_ventas(denue, hoy)
    return denue, pedidos, alias


@st.cache_data(show_spinner="Leyendo tus ventas…")
def leer_archivo_ventas(contenido: bytes, nombre: str) -> dict[str, pd.DataFrame]:
    import io

    if nombre.lower().endswith(".csv"):
        for cod in ("utf-8-sig", "latin-1"):
            try:
                return {"datos": pd.read_csv(io.BytesIO(contenido), encoding=cod)}
            except UnicodeDecodeError:
                continue
        raise ValueError("No se pudo leer el CSV.")
    return pd.read_excel(io.BytesIO(contenido), sheet_name=None)


@st.cache_data(show_spinner="Buscando a tus clientes en el directorio…")
def empate_cache(alias_items: tuple, universo: pd.DataFrame, exigencia: int, version: int) -> pd.DataFrame:
    return lg.empatar_clientes({k: list(v) for k, v in alias_items}, universo, exigencia)


@st.cache_data(show_spinner="Probando el radar con tus clientes…")
def backtest_cache(universo: pd.DataFrame, items: tuple) -> dict | None:
    return lg.backtest_radar(universo, dict(items))


def pesos_mx(v) -> str:
    return "—" if pd.isna(v) else f"${v:,.0f}"


# --------------------------------------------------------------------------
# Barra lateral: fuentes y filtros
# --------------------------------------------------------------------------

st.sidebar.title("📍 Radar de cobertura")
st.sidebar.caption("Prototipo para probar la lógica antes del piloto.")

st.sidebar.header("1. Negocios")
fuente = st.sidebar.radio(
    "¿De dónde salen los negocios?",
    ["Ejemplo ficticio", "INEGI (DENUE) — descarga", "Subir archivo del DENUE"],
    help="El DENUE es el directorio público del INEGI con todos los establecimientos del país.",
)

hoy = st.sidebar.date_input("Fecha de corte", value=date.today(), help="Los días sin comprar y las tendencias se calculan a esta fecha.")

denue, error_denue = None, None
if fuente.startswith("INEGI"):
    nombres = {v: k for k, v in lg.ESTADOS.items()}
    estado = st.sidebar.selectbox("Estado", list(nombres), index=list(nombres).index("San Luis Potosí"))
    try:
        denue = descargar_denue(nombres[estado])
    except Exception as e:
        error_denue = (
            "No se pudo descargar el directorio del INEGI desde aquí. "
            "Descárgalo tú desde https://www.inegi.org.mx/app/descarga/?ti=6 "
            "(elige el estado, formato CSV) y súbelo con la opción «Subir archivo del DENUE». "
            f"Detalle: {e}"
        )
elif fuente.startswith("Subir"):
    archivo_denue = st.sidebar.file_uploader("Archivo del DENUE (.zip o .csv)", type=["zip", "csv"])
    if archivo_denue is not None:
        try:
            denue = leer_denue_subido(archivo_denue.getvalue(), archivo_denue.name)
        except Exception as e:
            error_denue = f"No se pudo leer ese archivo: {e}"

st.sidebar.header("2. Ventas")
archivo_ventas = st.sidebar.file_uploader(
    "Historial de pedidos (.xlsx o .csv)",
    type=["xlsx", "csv"],
    help="Sirve el libro del CRM descargado como Excel (hojas de pedidos, clientes y vendedores) "
         "o cualquier tabla con fecha, cliente, vendedor y total.",
)
st.sidebar.caption("Tus archivos se procesan solo durante tu sesión; la app no los guarda.")

es_demo = fuente == "Ejemplo ficticio"
pedidos, alias = None, {}

if es_demo and archivo_ventas is None:
    denue, pedidos, alias = datos_demo(hoy)
elif es_demo:
    denue = lg.demo_denue()

if archivo_ventas is not None:
    try:
        libro = leer_archivo_ventas(archivo_ventas.getvalue(), archivo_ventas.name)
        pedidos, alias = lg.leer_ventas_libro(libro, hoy)
        if pedidos is None:  # no es el libro del CRM: pedir las columnas
            hoja = st.sidebar.selectbox("Hoja con los pedidos", list(libro)) if len(libro) > 1 else list(libro)[0]
            tabla = libro[hoja]
            sugeridas = lg.detectar_columnas(tabla)
            opciones = [None] + [str(c) for c in tabla.columns]
            st.sidebar.markdown("**Indica las columnas**")
            mapa = {}
            for campo, etiqueta in (("fecha", "Fecha"), ("cliente", "Cliente"), ("vendedor", "Vendedor (opcional)"), ("total", "Total $")):
                pos = opciones.index(sugeridas[campo]) if sugeridas[campo] in opciones else 0
                mapa[campo] = st.sidebar.selectbox(etiqueta, opciones, index=pos, key=f"col_{campo}")
            tabla.columns = [str(c) for c in tabla.columns]
            pedidos = lg.armar_pedidos(tabla, mapa, hoy)
            alias = {c: [c] for c in pedidos["cliente"].unique()}
    except Exception as e:
        st.sidebar.error(f"No se pudieron leer las ventas: {e}")
        pedidos, alias = None, {}

if archivo_ventas is not None and pedidos is not None and len(pedidos):
    st.sidebar.success(
        f"✅ Se leyeron **{len(pedidos):,} pedidos** de **{pedidos['cliente'].nunique():,} clientes** "
        f"({pedidos['fecha'].min():%d/%m/%Y} a {pedidos['fecha'].max():%d/%m/%Y})."
    )

st.sidebar.header("3. Filtros")
giros_sel = st.sidebar.multiselect("Giros", list(lg.GIROS), default=lg.GIROS_DEFAULT if not es_demo else list(lg.GIROS))
municipios_sel: list[str] = []
if denue is not None and not es_demo:
    lista_mun = sorted(denue["municipio"].unique())
    municipios_sel = st.sidebar.multiselect(
        "Municipios", lista_mun,
        default=[m for m in lista_mun if lg.normalizar(m) == "SAN LUIS POTOSI"],
        help="Vacío = todo el estado.",
    )

with st.sidebar.expander("Ajustes"):
    monto_minimo = st.number_input(
        "No contar pedidos menores a ($)", min_value=0, value=100, step=50,
        help="Sirve para dejar fuera muestras, cortesías y activaciones.",
    )
    exigencia = st.slider(
        "Exigencia al empatar clientes con el directorio", 70, 100, 85,
        help="Más alto = menos empates equivocados, pero más clientes sin encontrar.",
    )
    _vend = sorted(pedidos["vendedor"].dropna().astype(str).unique()) if pedidos is not None and "vendedor" in pedidos else []
    internos_txt = st.text_area(
        "Nombres internos (uno por línea)", value="\n".join(_vend), height=110,
        help="Compras de tu propio equipo o de la empresa. Se marcan como «Interno» y no cuentan en clientes ni rankings. "
             "Ya vienen los vendedores; agrega aquí al dueño u otros nombres.",
    )
internos = [x.strip() for x in internos_txt.splitlines() if x.strip()]

# --------------------------------------------------------------------------
# Encabezado
# --------------------------------------------------------------------------

st.title("Radar de cobertura")
if es_demo and archivo_ventas is not None:
    st.info(
        "Estás usando **tus ventas** con negocios de ejemplo. Si los nombres de tus clientes no son los del "
        "ejemplo, no habrá empates: para tus clientes reales elige «INEGI (DENUE)» en la barra lateral.",
        icon="ℹ️",
    )
elif es_demo:
    st.warning(
        "**Estás viendo DATOS DE EJEMPLO, totalmente inventados** (negocios, clientes, vendedores y ventas). "
        "Para usar datos reales elige «INEGI (DENUE)» en la barra lateral y sube tu historial de pedidos.",
        icon="⚠️",
    )
if error_denue:
    st.error(error_denue)
if denue is None:
    st.info("Elige o sube el directorio de negocios en la barra lateral para empezar.")
    st.stop()

universo = lg.filtrar_universo(denue, giros_sel, municipios_sel)
if universo.empty:
    st.info("No hay negocios con esos filtros. Agrega giros o municipios en la barra lateral.")
    st.stop()

hay_ventas = pedidos is not None and not pedidos.empty

tab_cob, tab_radar, tab_cli, tab_ven, tab_emp, tab_como = st.tabs(
    ["Cobertura", "Radar", "Clientes", "Vendedores", "Empate de clientes", "Cómo se calcula"]
)

# --------------------------------------------------------------------------
# Empate de clientes (se calcula primero porque todo lo demás depende de él)
# --------------------------------------------------------------------------

ids_cliente: dict[str, float] = {}
tipos_cli: dict[str, str] = {}
opciones_modelo: dict[str, str] = {}  # «cliente (negocio)» -> id en el directorio
with tab_emp:
    st.subheader("¿Cuáles negocios del directorio ya son tus clientes?")
    if not hay_ventas:
        st.info("Sube tu historial de pedidos para empatar a tus clientes con el directorio.")
    else:
        st.caption(
            "La app busca cada cliente por parecido de nombre dentro de los giros y municipios filtrados. "
            "Revisa la lista: **desmarca los empates equivocados**. Los clientes sin empate siguen contando "
            "en Clientes y Vendedores; solo no aparecen en el mapa."
        )
        empate = empate_cache(tuple((k, tuple(v)) for k, v in sorted(alias.items())), universo, exigencia, lg.VERSION_EMPATE)
        venta_cli = pedidos[pedidos["total"] >= monto_minimo].groupby("cliente")["total"].sum()
        empate = empate[empate["cliente"].isin(venta_cli.index)].reset_index(drop=True)
        empate["tipo"] = empate["cliente"].map(lg.clasificar_clientes(empate, internos))
        guard = st.session_state.get("clasif_guardada")
        if guard:  # lo que el usuario ya había decidido a mano y cargó de su archivo
            empate["tipo"] = [guard["tipo"].get(c, t) for c, t in zip(empate["cliente"], empate["tipo"])]
            empate["ok"] = [bool(guard["ok"].get(c, o)) for c, o in zip(empate["cliente"], empate["ok"])]
        subida = st.file_uploader("Cargar mi clasificación guardada (CSV)", type="csv", key="clasif_up",
                                  help="El archivo que descargaste antes con «Guardar mi clasificación».")
        if subida is not None and subida.file_id != st.session_state.get("clasif_id"):
            try:
                g = pd.read_csv(subida, dtype=str, keep_default_na=False)
                st.session_state["clasif_guardada"] = {
                    "tipo": dict(zip(g["cliente"], g["tipo"])),
                    "ok": {c: v.strip().lower() in ("true", "1", "si", "sí") for c, v in zip(g["cliente"], g["es_el_mismo"])},
                }
                ids_validos = set(universo["id"])
                st.session_state["empates_manuales"] = {
                    c: i for c, i in zip(g["cliente"], g["id_manual"]) if i and i in ids_validos
                }
                st.session_state["clasif_id"] = subida.file_id
                st.session_state["editor_v"] = st.session_state.get("editor_v", 0) + 1
                st.rerun()
            except Exception:
                st.error("No pude leer ese archivo. Debe ser el CSV que descargaste con «Guardar mi clasificación».")
        editado = st.data_editor(
            empate.sort_values(["ok", "similitud"], ascending=[False, False]),
            hide_index=True, width="stretch", key=f"editor_empate_{st.session_state.get('editor_v', 0)}",
            disabled=["cliente", "id", "negocio", "colonia", "municipio", "similitud", "nota"],
            column_order=["tipo", "ok", "cliente", "negocio", "colonia", "municipio", "similitud", "nota"],
            column_config={
                "tipo": st.column_config.SelectboxColumn(
                    "Tipo", options=lg.TIPOS_CLIENTE, required=True,
                    help="Solo los «Negocio» entran al mapa y al radar. «Interno» no cuenta en ningún total.",
                ),
                "nota": "Nota",
                "ok": st.column_config.CheckboxColumn("Es el mismo", help="Desmarca si el empate está mal."),
                "cliente": "Cliente (tus ventas)",
                "negocio": "Negocio en el directorio",
                "colonia": "Colonia", "municipio": "Municipio",
                "similitud": st.column_config.ProgressColumn("Parecido", min_value=0, max_value=100, format="%d"),
            },
        )
        buenos = editado[editado["ok"] & editado["id"].ne("") & editado["tipo"].eq("Negocio")]
        for _, f in buenos.iterrows():
            ids_cliente[f["id"]] = ids_cliente.get(f["id"], 0.0) + float(venta_cli.get(f["cliente"], 0.0))
        tipos_cli = dict(zip(editado["cliente"], editado["tipo"]))
        opciones_modelo = {f"{f['cliente']}": f["id"] for _, f in buenos.sort_values("cliente").iterrows()}
        # Empates hechos a mano (clientes tipo «Negocio» que la app no encontró sola)
        sin_empate = editado[editado["tipo"].eq("Negocio") & ~(editado["ok"] & editado["id"].ne(""))]
        manuales = {c: i for c, i in st.session_state.get("empates_manuales", {}).items() if c in set(sin_empate["cliente"])}
        for c, i in manuales.items():
            ids_cliente[i] = ids_cliente.get(i, 0.0) + float(venta_cli.get(c, 0.0))
            opciones_modelo[c] = i
        cuenta = editado["tipo"].value_counts()
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Clientes con venta", len(empate) - int(cuenta.get("Interno", 0)))
        c2.metric("Negocios en el directorio", len(buenos) + len(manuales))
        c3.metric("Negocios sin encontrar", int((editado["tipo"].eq("Por revisar")).sum()))
        c4.metric("Personas, corporativos y eventos", int(cuenta.reindex(["Persona", "Corporativo", "Evento"]).fillna(0).sum()))
        guardar = editado[["cliente", "tipo", "ok"]].rename(columns={"ok": "es_el_mismo"}).copy()
        guardar["id_manual"] = guardar["cliente"].map(manuales).fillna("")
        st.download_button(
            "💾 Guardar mi clasificación (CSV)", guardar.to_csv(index=False).encode("utf-8-sig"),
            file_name="clasificacion_clientes.csv", mime="text/csv",
            help="Descárgala cuando termines de clasificar y súbela la próxima vez para no repetir el trabajo.",
        )
        st.caption(
            "«Por revisar» son clientes que no empataron: si son bares o restaurantes, cámbialos a «Negocio» "
            "(o busca su nombre en el directorio); si son personas, cámbialos a «Persona»."
        )

        # ---- Buscar a mano en el directorio ----
        faltan = list(sin_empate.sort_values("cliente")["cliente"])
        with st.expander(f"🔎 Buscar en el directorio los {len(faltan)} negocios que no encontró solos "
                         f"({len(manuales)} ya asignados)", expanded=bool(faltan) and not manuales):
            if not faltan:
                st.write("No hay negocios pendientes de buscar.")
            else:
                st.caption("Elige un cliente, busca su nombre en el directorio y asígnalo. Así cuenta para el mapa y el radar.")
                cli_sel = st.selectbox(
                    "Cliente", faltan, format_func=lambda c: ("✅ " if c in manuales else "") + c, key="manual_cliente",
                )
                consulta = st.text_input("Buscar en el directorio por nombre", value=cli_sel, key=f"manual_q_{cli_sel}")
                cand = lg.buscar_en_directorio(consulta, universo)
                if cand.empty:
                    st.info("Sin resultados. Prueba con menos palabras o revisa que el giro y el municipio estén en el filtro.")
                else:
                    opts = {f"{r.nombre} · {r.colonia} · {r.actividad[:40]} ({r.similitud})": r.id for r in cand.itertuples()}
                    pick = st.selectbox("Negocio del directorio", list(opts), key=f"manual_pick_{cli_sel}")
                    b1, b2 = st.columns([1, 3])
                    if b1.button("Asignar", type="primary", key=f"manual_ok_{cli_sel}"):
                        st.session_state.setdefault("empates_manuales", {})[cli_sel] = opts[pick]
                        st.rerun()
                    if cli_sel in manuales and b2.button("Quitar este empate", key=f"manual_rm_{cli_sel}"):
                        st.session_state["empates_manuales"].pop(cli_sel, None)
                        st.rerun()
            if manuales:
                nom = universo.set_index("id")["nombre"].to_dict()
                st.dataframe(
                    pd.DataFrame({"Cliente": list(manuales), "Negocio en el directorio": [nom.get(i, "") for i in manuales.values()]}),
                    hide_index=True, width="stretch",
                )
        st.caption(
            "Un cliente puede no aparecer porque está en otro giro o municipio, porque el directorio lo "
            "registra con otro nombre, o porque el negocio abrió después de la última actualización del INEGI."
        )

universo = universo.assign(es_cliente=universo["id"].isin(ids_cliente.keys()))

# Pedidos que cuentan en Clientes y Vendedores (según el tipo de cliente)
pedidos_an = pedidos
if hay_ventas:
    tipos_ver = st.sidebar.multiselect(
        "4. Tipos de cliente que cuentan", lg.TIPOS_CLIENTE, default=lg.TIPOS_DEFAULT,
        help="Afecta las pestañas Clientes y Vendedores. Por defecto no cuentan las compras internas.",
    )
    pedidos_an = pedidos[pedidos["cliente"].map(tipos_cli).fillna("Por revisar").isin(tipos_ver)]

# --------------------------------------------------------------------------
# Radar (se calcula aquí porque el mapa de cobertura lo usa)
# --------------------------------------------------------------------------

with tab_radar:
    st.subheader("Negocios donde falta tu producto, ordenados")
    if not ids_cliente:
        st.info(
            "Todavía no hay clientes empatados, así que el radar no tiene de quién aprender: "
            "solo ordena por datos de contacto. Sube tus ventas para que compare contra tus clientes."
        )
    with st.expander("Ajustar qué pesa más en el puntaje"):
        cols = st.columns(4)
        pesos = {
            "giro": cols[0].slider("Mismo giro que tus clientes", 0, 100, lg.PESOS_DEFAULT["giro"]),
            "tamano": cols[1].slider("Tamaño parecido", 0, 100, lg.PESOS_DEFAULT["tamano"]),
            "cercania": cols[2].slider("Cerca de un cliente actual", 0, 100, lg.PESOS_DEFAULT["cercania"]),
            "contacto": cols[3].slider("Tiene teléfono o web", 0, 100, lg.PESOS_DEFAULT["contacto"]),
        }
    # ---- ¿A qué tipo de cliente quieres llegar? ----
    st.markdown("**¿A qué tipo de cliente quieres llegar?**")
    perfil_sel = st.radio(
        "Perfil", ["Recomendado", "Exclusivo / alta gama", "Personalizado"], horizontal=True,
        label_visibility="collapsed", key="perfil_radar",
        help="Recomendado: negocios parecidos a tus clientes actuales. Exclusivo: además deja fuera negocios populares "
             "y de menos de 6 personas. Personalizado: tú pones todos los filtros.",
    )
    kp = {"Recomendado": "rec", "Exclusivo / alta gama": "exc", "Personalizado": "per"}[perfil_sel]
    excl = perfil_sel == "Exclusivo / alta gama"
    st.caption({
        "rec": "Te muestra los negocios más parecidos a tus clientes actuales (giro, tamaño y cercanía).",
        "exc": "Parecidos a tus clientes, pero sin taquerías, fondas, abarrotes y similares, y con al menos 6 personas. "
               "Para elegir mejor, escoge abajo cuáles de tus clientes son el modelo a seguir.",
        "per": "Elige abajo exactamente qué buscas: tamaño, tipo de negocio, colonias y palabras.",
    }[kp])

    with st.expander("Afinar el perfil", expanded=perfil_sel != "Recomendado"):
        modelo_sel = st.multiselect(
            "Clientes modelo: ¿a cuáles de tus clientes quieres que se parezcan los prospectos?",
            list(opciones_modelo), key=f"modelo_{kp}",
            help="Vacío = todos tus clientes. Si escoges solo tus mejores lugares, el radar busca negocios parecidos a esos.",
        )
        estratos = sorted(universo["tamano"].dropna().unique(), key=lg.tamano_num)
        g1, g2 = st.columns(2)
        tam_min = g1.select_slider(
            "Tamaño mínimo (personal ocupado)", options=["Cualquiera"] + estratos,
            value=("6 a 10 personas" if excl and "6 a 10 personas" in estratos else "Cualquiera"), key=f"tam_{kp}",
        )
        actividades = g2.multiselect("Tipo de negocio (actividad)", sorted(universo["actividad"].unique()), key=f"act_{kp}")
        g3, g4 = st.columns(2)
        colonias_inc = g3.multiselect(
            "Solo estas colonias", sorted(universo["colonia"].unique()), key=f"cinc_{kp}",
            help="Vacío = todas. Útil para limitarte a las zonas que consideras de buen nivel.",
        )
        colonias_exc = g4.multiselect("Excluir estas colonias", sorted(universo["colonia"].unique()), key=f"cexc_{kp}")
        g5, g6 = st.columns(2)
        pal_exc = g5.text_area(
            "Excluir si el nombre o giro contiene (separado por comas)", height=90, key=f"pexc_{kp}",
            value=lg.PALABRAS_POPULARES if excl else "",
        )
        pal_inc = g6.text_area(
            "Solo si el nombre o giro contiene (separado por comas)", height=90, key=f"pinc_{kp}",
            help="Ej.: mezcal, vinos, terraza, cantina. Vacío = no filtra.",
        )
        con_cont = st.checkbox("Solo negocios con teléfono, correo o web", key=f"cont_{kp}")
        ver_suc = st.checkbox(
            "Mostrar también posibles sucursales de mis clientes", key=f"suc_{kp}",
            help="Negocios a menos de 150 m de un cliente y con casi el mismo nombre (ej. «La Bocanita» junto a «La Bocana»). "
                 "Por defecto se ocultan porque ya son tu cliente.",
        )

    ids_modelo = {opciones_modelo[m] for m in modelo_sel} if modelo_sel else None
    radar_base = lg.calcular_radar(universo.drop(columns="es_cliente"), ids_cliente, pesos, ids_modelo)
    radar = lg.aplicar_perfil(radar_base, {
        "tamano_min": 0 if tam_min == "Cualquiera" else lg.tamano_num(tam_min),
        "actividades": actividades, "colonias_incluir": colonias_inc, "colonias_excluir": colonias_exc,
        "excluir_palabras": pal_exc, "incluir_palabras": pal_inc, "con_contacto": con_cont,
        "ocultar_sucursales": not ver_suc,
    })
    if len(radar_base):
        st.caption(f"**{len(radar):,}** de {len(radar_base):,} negocios cumplen este perfil.")
    if radar.empty:
        st.warning("Ningún negocio cumple este perfil. Quita algún filtro (tamaño, palabras o colonias).")

    with st.expander("🎯 ¿Qué tan bien acierta el radar? (prueba con tus propios clientes)"):
        bt = backtest_cache(universo.drop(columns="es_cliente"), tuple(sorted(ids_cliente.items())))
        if not bt:
            st.info("Necesito al menos 6 clientes empatados con el directorio para probarlo.")
        else:
            act, mej = bt["actual"], bt["mejor"]
            st.caption(
                f"Escondo cada uno de tus **{bt['n']}** clientes, armo el radar con los demás y veo en qué lugar "
                "habría quedado entre todos los negocios donde no vendes. Al azar caería a la mitad de la lista (50 %) "
                "y solo 10 % de los clientes quedaría en el top 10 %."
            )
            m1, m2, m3 = st.columns(3)
            m1.metric("Lugar típico en la lista", f"top {act['mediana_percentil']:.0f} %", help="Mediana. Menor es mejor; 50 % = azar.")
            m2.metric("Clientes que habría encontrado en el top 10 %", f"{act['top10']:.0f} %", help="Azar = 10 %.")
            m3.metric("Clientes que habría encontrado en el top 20 %", f"{act['top20']:.0f} %", help="Azar = 20 %.")
            st.markdown(
                f"**Mejor combinación de pesos probada:** giro {mej['pesos']['giro']}, tamaño {mej['pesos']['tamano']}, "
                f"cercanía {mej['pesos']['cercania']}, contacto {mej['pesos']['contacto']} → "
                f"top 20 %: {mej['top20']:.0f} % (con los pesos actuales: {act['top20']:.0f} %)."
            )
            st.caption(
                "Con pocos clientes esta combinación puede estar «memorizando» tus datos. "
                "Úsala solo si supera claramente a la actual (más de 10 puntos); si no, deja los pesos como están."
            )

    f1, f2, f3 = st.columns([2, 2, 1])
    giro_r = f1.multiselect("Giro", sorted(radar["giro"].unique()), key="radar_giro")
    col_r = f2.multiselect("Colonia", sorted(radar["colonia"].unique()), key="radar_col")
    top_n = f3.number_input("Cuántos mostrar", 10, 500, 30, step=10)
    vista = radar
    if giro_r:
        vista = vista[vista["giro"].isin(giro_r)]
    if col_r:
        vista = vista[vista["colonia"].isin(col_r)]
    vista = vista.head(int(top_n))

    st.dataframe(
        vista, hide_index=True, width="stretch",
        column_order=["puntaje", "nombre", "colonia", "motivo", "telefono", "mapa", "giro", "tamano"],
        column_config={
            "puntaje": st.column_config.ProgressColumn("Puntaje", min_value=0, max_value=100, format="%.0f"),
            "nombre": "Negocio", "giro": "Giro", "colonia": "Colonia",
            "motivo": st.column_config.TextColumn("Por qué", width="large"),
            "tamano": "Personal", "telefono": "Teléfono",
            "mapa": st.column_config.LinkColumn("Ubicación", display_text="Ver mapa"),
        },
    )
    st.caption(
        "El puntaje es un **índice de parecido con tus clientes actuales, no una probabilidad de compra**. "
        "Lo que hay que comprobar en el piloto es si los negocios de arriba compran más que los de abajo."
    )
    exportar = vista[["puntaje", "nombre", "giro", "actividad", "motivo", "calle", "numero", "colonia",
                      "municipio", "telefono", "tamano", "km_cliente", "mapa"]]
    st.download_button(
        "Descargar esta lista (CSV)", exportar.to_csv(index=False).encode("utf-8-sig"),
        file_name="radar_prospectos.csv", mime="text/csv",
    )

# --------------------------------------------------------------------------
# Cobertura
# --------------------------------------------------------------------------

with tab_cob:
    st.subheader("Dónde ya estás y dónde falta")
    n_uni, n_cli = len(universo), int(universo["es_cliente"].sum())
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Negocios en la zona", f"{n_uni:,}")
    k2.metric("Ya son clientes", f"{n_cli:,}")
    n_obj = int(len(radar_base) * 0.20)  # mercado objetivo: el 20 % del radar que más se parece a tus clientes
    cob = f"{n_cli / (n_cli + n_obj) * 100:.0f}%" if n_obj and n_cli else "—"
    k3.metric(
        "Cobertura del mercado objetivo", cob,
        help="Clientes actuales ÷ (clientes + el 20 % de negocios que más se parece a ellos). "
             "Ese 20 % es donde la prueba del radar encuentra a la mayoría de tus clientes, así que es tu mercado real. "
             "Dividir entre todos los negocios de la zona daría un número sin sentido.",
    )
    k4.metric("Prospectos por visitar en ese mercado", f"{n_obj:,}")

    n_top = st.slider("Prospectos del radar a resaltar en el mapa", 0, 200, 30, step=10)
    ids_top = set(radar.head(n_top)["id"])
    puntos = universo[["id", "nombre", "giro", "colonia", "lat", "lon", "es_cliente"]].copy()
    puntos["estado"] = "Sin cubrir"
    puntos.loc[puntos["id"].isin(ids_top), "estado"] = "Prospecto recomendado"
    puntos.loc[puntos["es_cliente"], "estado"] = "Cliente actual"

    def capa(estado: str, color: str, radio: int, opacidad: float) -> pdk.Layer:
        rgb = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
        return pdk.Layer(
            "ScatterplotLayer", data=puntos[puntos["estado"] == estado],
            get_position="[lon, lat]", get_fill_color=rgb, get_line_color=[255, 255, 255],
            stroked=True, line_width_min_pixels=1, opacity=opacidad,
            get_radius=radio, radius_min_pixels=3 if estado == "Sin cubrir" else 5,
            radius_max_pixels=14, pickable=True,
        )

    st.pydeck_chart(
        pdk.Deck(
            map_style=None,
            initial_view_state=pdk.ViewState(
                latitude=float(puntos["lat"].median()), longitude=float(puntos["lon"].median()), zoom=11.5
            ),
            layers=[capa("Sin cubrir", GRIS, 25, 0.35), capa("Prospecto recomendado", NARANJA, 45, 0.95),
                    capa("Cliente actual", AZUL, 45, 0.95)],
            tooltip={"text": "{nombre}\n{giro} · {colonia}\n{estado}"},
        ),
        height=520,
    )
    st.markdown(
        f"<span style='color:{AZUL}'>●</span> Cliente actual &nbsp;&nbsp; "
        f"<span style='color:{NARANJA}'>●</span> Prospecto recomendado &nbsp;&nbsp; "
        f"<span style='color:{GRIS}'>●</span> Sin cubrir",
        unsafe_allow_html=True,
    )

    a, b = st.columns(2)
    por_giro = universo.groupby("giro").agg(negocios=("id", "size"), clientes=("es_cliente", "sum")).reset_index()
    por_giro["cobertura_pct"] = (por_giro["clientes"] / por_giro["negocios"] * 100).round(1)
    a.markdown("**Cobertura por giro**")
    a.dataframe(
        por_giro.sort_values("negocios", ascending=False), hide_index=True, width="stretch",
        column_config={"giro": "Giro", "negocios": "Negocios", "clientes": "Clientes",
                       "cobertura_pct": st.column_config.NumberColumn("Cobertura", format="%.1f%%")},
    )
    por_col = universo.groupby("colonia").agg(negocios=("id", "size"), clientes=("es_cliente", "sum")).reset_index()
    por_col["sin_cubrir"] = por_col["negocios"] - por_col["clientes"]
    b.markdown("**Colonias con más negocios sin cubrir**")
    b.dataframe(
        por_col.sort_values("sin_cubrir", ascending=False).head(15), hide_index=True, width="stretch",
        column_config={"colonia": "Colonia", "negocios": "Negocios", "clientes": "Clientes", "sin_cubrir": "Sin cubrir"},
    )

# --------------------------------------------------------------------------
# Clientes
# --------------------------------------------------------------------------

ICONO_RITMO = {"Al corriente": "🟢 Al corriente", "Atrasado": "🟠 Atrasado", "Inactivo": "🔴 Inactivo", "Nuevo": "🆕 Nuevo"}
ICONO_TEND = {"Subiendo": "▲ Subiendo", "Bajando": "▼ Bajando", "Estable": "● Estable",
              "Sin historial": "· Sin historial", "Sin compras recientes": "▼ Sin compras recientes"}

with tab_cli:
    st.subheader("Ficha de clientes y alertas")
    if not hay_ventas:
        st.info("Sube tu historial de pedidos para ver antigüedad, frecuencia, volumen y alertas por cliente.")
    else:
        ficha = lg.ficha_clientes(pedidos_an, hoy, monto_minimo)
        atrib = lg.atribucion_clientes(pedidos_an[pedidos_an["fecha"] <= pd.Timestamp(hoy)], monto_minimo)
        ficha = ficha.merge(atrib[["cliente", "vendedor"]], on="cliente", how="left")

        atrasados = ficha[ficha["ritmo"].isin(["Atrasado", "Inactivo"])].sort_values("venta_total", ascending=False)
        bajando = ficha[ficha["tendencia"].isin(["Bajando", "Sin compras recientes"])].sort_values("venta_anterior", ascending=False)
        subiendo = ficha[ficha["tendencia"] == "Subiendo"].sort_values("venta_reciente", ascending=False)
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Clientes", len(ficha))
        k2.metric("Fuera de su ritmo de compra", len(atrasados))
        k3.metric("Con ventas bajando", len(bajando))
        k4.metric("Con ventas subiendo", len(subiendo))

        cfg_alerta = {
            "cliente": "Cliente", "vendedor": "Lo consiguió",
            "frecuencia_dias": st.column_config.NumberColumn("Compra cada (días)", format="%.0f"),
            "dias_sin_comprar": "Días sin comprar",
            "ultima_compra": st.column_config.DateColumn("Última compra", format="DD/MM/YYYY"),
            "venta_total": st.column_config.NumberColumn("Venta acumulada", format="dollar"),
            "ventana_dias": st.column_config.NumberColumn("Periodo comparado (días)"),
            "venta_anterior": st.column_config.NumberColumn("Antes", format="dollar"),
            "venta_reciente": st.column_config.NumberColumn("Ahora", format="dollar"),
            "cambio_pct": st.column_config.NumberColumn("Cambio", format="%.0f%%"),
        }
        cols_tend = ["cliente", "vendedor", "ventana_dias", "venta_anterior", "venta_reciente", "cambio_pct"]
        s1, s2, s3 = st.tabs([
            f"🟠 Ya debieron recomprar ({len(atrasados)})", f"▼ Ventas bajando ({len(bajando)})",
            f"▲ Ventas subiendo ({len(subiendo)})",
        ])
        s1.dataframe(
            atrasados[["cliente", "vendedor", "frecuencia_dias", "dias_sin_comprar", "ultima_compra", "venta_total"]],
            hide_index=True, width="stretch", column_config=cfg_alerta,
        )
        s2.dataframe(bajando[cols_tend], hide_index=True, width="stretch", column_config=cfg_alerta)
        s3.dataframe(subiendo[cols_tend], hide_index=True, width="stretch", column_config=cfg_alerta)
        st.caption(
            "«Antes» y «Ahora» comparan dos periodos iguales y seguidos, del largo que le toca a cada cliente según "
            "su frecuencia (mínimo 90 días). Ojo con la temporada: en la tabla completa viene además el cambio contra "
            "el mismo periodo del año anterior, cuando hay historial suficiente."
        )

        st.markdown("**Todos los clientes**")
        tabla = ficha.assign(ritmo=ficha["ritmo"].map(ICONO_RITMO), tendencia=ficha["tendencia"].map(ICONO_TEND))
        st.dataframe(
            tabla.sort_values("venta_total", ascending=False), hide_index=True, width="stretch",
            column_order=["cliente", "vendedor", "antiguedad_meses", "compras", "frecuencia_dias", "ticket_promedio",
                          "venta_total", "ultima_compra", "dias_sin_comprar", "ritmo", "tendencia", "cambio_pct",
                          "cambio_vs_anio_pct"],
            column_config={
                "cliente": "Cliente", "vendedor": "Lo consiguió",
                "antiguedad_meses": st.column_config.NumberColumn("Antigüedad (meses)", format="%.0f"),
                "compras": "Compras",
                "frecuencia_dias": st.column_config.NumberColumn("Compra cada (días)", format="%.0f"),
                "ticket_promedio": st.column_config.NumberColumn("Pedido promedio", format="dollar"),
                "venta_total": st.column_config.NumberColumn("Venta acumulada", format="dollar"),
                "ultima_compra": st.column_config.DateColumn("Última compra", format="DD/MM/YYYY"),
                "dias_sin_comprar": "Días sin comprar", "ritmo": "Ritmo", "tendencia": "Tendencia",
                "cambio_pct": st.column_config.NumberColumn("Cambio", format="%.0f%%"),
                "cambio_vs_anio_pct": st.column_config.NumberColumn("Vs. año anterior", format="%.0f%%"),
            },
        )

        st.markdown("**Detalle de un cliente**")
        elegido = st.selectbox("Cliente", ficha.sort_values("venta_total", ascending=False)["cliente"], label_visibility="collapsed")
        f = ficha[ficha["cliente"] == elegido].iloc[0]
        d1, d2, d3, d4, d5 = st.columns(5)
        d1.metric("Antigüedad", f"{f['antiguedad_meses']:.0f} meses")
        d2.metric("Compra cada", "—" if pd.isna(f["frecuencia_dias"]) else f"{f['frecuencia_dias']:.0f} días")
        d3.metric("Pedido promedio", pesos_mx(f["ticket_promedio"]))
        d4.metric("Venta acumulada", pesos_mx(f["venta_total"]))
        d5.metric("Días sin comprar", int(f["dias_sin_comprar"]))
        st.markdown(
            f"Cliente desde **{f['primera_compra'].strftime('%d/%m/%Y')}** · {int(f['compras'])} compras · "
            f"Ritmo: **{ICONO_RITMO[f['ritmo']]}** · Tendencia: **{ICONO_TEND[f['tendencia']]}** · "
            f"Lo consiguió: **{f['vendedor']}**"
        )
        det = pedidos_an[(pedidos_an["cliente"] == elegido) & (pedidos_an["total"] >= monto_minimo) & (pedidos_an["fecha"] <= pd.Timestamp(hoy))]
        mensual = det.set_index("fecha")["total"].resample("MS").sum().reset_index()
        mensual["mes"] = mensual["fecha"].dt.strftime("%Y-%m")
        st.altair_chart(
            alt.Chart(mensual).mark_bar(color=AZUL, cornerRadiusEnd=4, size=18).encode(
                x=alt.X("mes:O", title=None, axis=alt.Axis(labelAngle=0)),
                y=alt.Y("total:Q", title="Venta del mes ($)", axis=alt.Axis(format=",.0f", grid=True)),
                tooltip=[alt.Tooltip("mes:O", title="Mes"), alt.Tooltip("total:Q", title="Venta", format="$,.0f")],
            ).properties(height=260),
            width="stretch",
        )

# --------------------------------------------------------------------------
# Vendedores
# --------------------------------------------------------------------------

with tab_ven:
    st.subheader("Qué vendedor consiguió a cuál cliente y cuánto lleva vendido")
    if not hay_ventas:
        st.info("Sube tu historial de pedidos para ver el tablero de vendedores.")
    else:
        periodos = {"Últimos 30 días": 30, "Últimos 90 días": 90, "Últimos 12 meses": 365, "Todo el historial": None}
        periodo = st.radio("Periodo", list(periodos), index=1, horizontal=True)
        desde = hoy - timedelta(days=periodos[periodo]) if periodos[periodo] else None
        tab = lg.tablero_vendedores(pedidos_an, hoy, desde, monto_minimo)
        if tab.empty:
            st.info("No hay pedidos en ese periodo.")
        else:
            k1, k2, k3 = st.columns(3)
            k1.metric("Venta del periodo", pesos_mx(tab["venta"].sum()))
            k2.metric("Clientes nuevos", int(tab["clientes_nuevos"].sum()))
            k3.metric("De ellos, ya recompraron", int(tab["clientes_ganados"].sum()))
            st.altair_chart(
                alt.Chart(tab).mark_bar(color=AZUL, cornerRadiusEnd=4, size=22).encode(
                    y=alt.Y("vendedor:N", sort="-x", title=None),
                    x=alt.X("venta:Q", title="Venta del periodo ($)", axis=alt.Axis(format=",.0f")),
                    tooltip=[alt.Tooltip("vendedor:N", title="Vendedor"), alt.Tooltip("venta:Q", title="Venta", format="$,.0f"),
                             alt.Tooltip("pedidos:Q", title="Pedidos"), alt.Tooltip("clientes_nuevos:Q", title="Clientes nuevos")],
                ).properties(height=max(120, 46 * len(tab))),
                width="stretch",
            )
            st.dataframe(
                tab, hide_index=True, width="stretch",
                column_config={
                    "vendedor": "Vendedor", "venta": st.column_config.NumberColumn("Venta", format="dollar"),
                    "pedidos": "Pedidos", "ticket_promedio": st.column_config.NumberColumn("Pedido promedio", format="dollar"),
                    "clientes_atendidos": "Clientes atendidos", "clientes_nuevos": "Clientes nuevos",
                    "clientes_ganados": st.column_config.NumberColumn("Nuevos que recompraron", help="Cuentan como cliente ganado hasta la segunda compra."),
                },
            )
        st.markdown("**Quién consiguió a quién**")
        atrib_v = lg.atribucion_clientes(pedidos_an[pedidos_an["fecha"] <= pd.Timestamp(hoy)], monto_minimo)
        filtro_v = st.multiselect("Vendedor", sorted(atrib_v["vendedor"].unique()), key="atrib_vend")
        if filtro_v:
            atrib_v = atrib_v[atrib_v["vendedor"].isin(filtro_v)]
        st.dataframe(
            atrib_v, hide_index=True, width="stretch",
            column_config={
                "cliente": "Cliente", "vendedor": "Lo consiguió",
                "primera_compra": st.column_config.DateColumn("Primera compra", format="DD/MM/YYYY"),
                "compras": "Compras", "venta_total": st.column_config.NumberColumn("Venta acumulada", format="dollar"),
                "ganado": st.column_config.CheckboxColumn("Ya recompró"),
            },
        )
        st.caption("Regla de atribución: el cliente es de quien le levantó su primer pedido. Cuenta como ganado hasta que recompra.")

# --------------------------------------------------------------------------
# Cómo se calcula
# --------------------------------------------------------------------------

with tab_como:
    st.subheader("Cómo se calcula cada cosa")
    st.markdown(
        """
**Universo de negocios.** Sale del DENUE del INEGI, filtrado por los giros y municipios que elijas.
El INEGI lo actualiza por periodos: puede traer negocios que ya cerraron y no traer los más nuevos.

**Empate de clientes.** Cada cliente de tus ventas se busca en el directorio por parecido de nombre
(70 % coincidencia de palabras, 30 % parecido letra a letra, ignorando «restaurante», «bar», «S.A. de C.V.», etc.).
Solo toma un negocio por cliente: si un cliente tiene varias sucursales, hoy solo marca una.
Los empates se pueden corregir a mano en su pestaña.

**Radar.** A cada negocio donde no estás se le pone un puntaje de 0 a 100 con cuatro señales:

| Señal | Qué mide | Peso inicial |
|---|---|---|
| Mismo giro | Qué tanto de tu venta viene de negocios con esa misma actividad | 40 |
| Tamaño parecido | Si tiene un rango de personal como el de tus clientes | 20 |
| Cercanía | Distancia al cliente actual más cercano | 25 |
| Contacto | Si el directorio trae teléfono, correo o página web | 15 |

El puntaje es un índice de parecido, **no** una probabilidad de compra. Eso se comprueba en el piloto.

**Ficha del cliente.**
- *Compra cada*: días promedio entre sus compras.
- *Ritmo*: días sin comprar contra su propia frecuencia. Hasta 1.5 veces es «al corriente»; hasta 3 veces, «atrasado»; más, «inactivo».
- *Tendencia*: venta del periodo reciente contra el periodo anterior del mismo largo (3 veces su frecuencia, mínimo 90 días). Sube o baja si cambia 20 % o más.
- Con menos de 3 compras no hay ritmo ni tendencia: aparece como nuevo.
- Mide lo que el cliente te compra a ti, no lo que él vende.

**Vendedores.** Un cliente es de quien le levantó su primer pedido, y cuenta como ganado hasta la segunda compra.

**Perfil del cliente al que quieres llegar.** El INEGI no dice si un lugar es «de buen gusto» o exclusivo, así que la app lo aproxima con lo que sí sabe: a quién ya le vendes (clientes modelo), el tamaño del negocio, el tipo de negocio, la colonia y palabras en el nombre. El perfil «Exclusivo» solo es un punto de partida; lo más confiable es escoger tus clientes modelo y las colonias que tú consideras buenas.

**Tipo de cliente.** No todos tus clientes son bares o restaurantes: también hay personas, empresas, eventos y compras de tu propio equipo. La app propone un tipo para cada uno y lo puedes corregir en «Empate de clientes». Solo los «Negocio» alimentan el mapa y el radar; los «Interno» no cuentan en ningún total.

**Sucursales.** Si varios clientes empatan con el mismo negocio del directorio (por ejemplo, sucursales de una cadena), solo el de mejor parecido queda empatado; los demás se marcan como «posible sucursal».

**Pedidos chicos.** Los pedidos por debajo del monto mínimo (ajustable) no cuentan: son muestras o cortesías.
        """
    )
