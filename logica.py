"""Lógica del Radar de cobertura (sin interfaz).

Todo lo que calcula la app vive aquí para poder probarlo sin abrir Streamlit:
lectura del DENUE, lectura de ventas, empate de clientes contra el directorio,
puntaje del radar, ficha de clientes con alertas y tablero de vendedores.
"""
from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from datetime import date, timedelta

import itertools

import numpy as np
import pandas as pd
from rapidfuzz import fuzz, process

# --------------------------------------------------------------------------
# Catálogos
# --------------------------------------------------------------------------

# Giros comerciales -> prefijos de la clave SCIAN (columna codigo_act del DENUE)
GIROS: dict[str, tuple[str, ...]] = {
    "Restaurantes y cafeterías": ("7225",),
    "Bares, cantinas y centros nocturnos": ("7224",),
    "Tiendas de vinos, licores y cerveza": ("46121",),
    "Abarrotes y ultramarinos": ("46111",),
    "Supermercados y minisúper": ("4621",),
    "Hoteles y hospedaje": ("7211",),
    "Mayoristas de bebidas": ("4312",),
}
GIROS_DEFAULT = [
    "Restaurantes y cafeterías",
    "Bares, cantinas y centros nocturnos",
    "Tiendas de vinos, licores y cerveza",
]

ESTADOS: dict[str, str] = {
    "01": "Aguascalientes", "02": "Baja California", "03": "Baja California Sur",
    "04": "Campeche", "05": "Coahuila", "06": "Colima", "07": "Chiapas",
    "08": "Chihuahua", "09": "Ciudad de México", "10": "Durango",
    "11": "Guanajuato", "12": "Guerrero", "13": "Hidalgo", "14": "Jalisco",
    "15": "Estado de México", "16": "Michoacán", "17": "Morelos", "18": "Nayarit",
    "19": "Nuevo León", "20": "Oaxaca", "21": "Puebla", "22": "Querétaro",
    "23": "Quintana Roo", "24": "San Luis Potosí", "25": "Sinaloa", "26": "Sonora",
    "27": "Tabasco", "28": "Tamaulipas", "29": "Tlaxcala", "30": "Veracruz",
    "31": "Yucatán", "32": "Zacatecas",
}

# Columnas del DENUE que usa la app -> nombre interno
_DENUE_COLS = {
    "id": "id",
    "nom_estab": "nombre",
    "raz_social": "razon_social",
    "codigo_act": "codigo_act",
    "nombre_act": "actividad",
    "per_ocu": "tamano",
    "nom_vial": "calle",
    "numero_ext": "numero",
    "nomb_asent": "colonia",
    "cod_postal": "cp",
    "municipio": "municipio",
    "telefono": "telefono",
    "correoelec": "correo",
    "www": "web",
    "latitud": "lat",
    "longitud": "lon",
}
COLUMNAS_UNIVERSO = list(_DENUE_COLS.values())


# --------------------------------------------------------------------------
# Lectura del DENUE
# --------------------------------------------------------------------------

def urls_denue(cve_ent: str) -> list[str]:
    """Direcciones de la descarga masiva del INEGI para un estado.

    Los estados grandes vienen partidos en varios archivos (_1, _2).
    """
    base = "https://www.inegi.org.mx/contenidos/masiva/denue"
    return [
        f"{base}/denue_{cve_ent}_csv.zip",
        f"{base}/denue_{cve_ent}_1_csv.zip",
        f"{base}/denue_{cve_ent}_2_csv.zip",
    ]


def _csv_del_zip(contenido: bytes) -> bytes:
    """Devuelve el CSV de datos que viene dentro del zip del INEGI."""
    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
        candidatos = [
            i for i in z.infolist()
            if i.filename.lower().endswith(".csv")
            and "diccionario" not in i.filename.lower()
            and "metadato" not in i.filename.lower()
            and "catalogo" not in i.filename.lower()
        ]
        if not candidatos:
            raise ValueError("El zip no trae ningún archivo CSV de datos.")
        mayor = max(candidatos, key=lambda i: i.file_size)
        return z.read(mayor)


def leer_denue(contenido: bytes, nombre_archivo: str = "") -> pd.DataFrame:
    """Lee un archivo del DENUE (zip o csv) y lo deja con columnas internas."""
    es_zip = nombre_archivo.lower().endswith(".zip") or contenido[:2] == b"PK"
    crudo = _csv_del_zip(contenido) if es_zip else contenido

    df = None
    for codificacion in ("utf-8", "latin-1"):
        try:
            df = pd.read_csv(
                io.BytesIO(crudo),
                dtype=str,
                encoding=codificacion,
                usecols=lambda c: c.strip().lower() in _DENUE_COLS,
            )
            break
        except UnicodeDecodeError:
            continue
    if df is None or df.empty:
        raise ValueError("No se pudo leer el archivo del DENUE.")

    df.columns = [c.strip().lower() for c in df.columns]
    faltan = {"nom_estab", "codigo_act", "latitud", "longitud"} - set(df.columns)
    if faltan:
        raise ValueError(
            "El archivo no parece del DENUE; faltan columnas: " + ", ".join(sorted(faltan))
        )
    df = df.rename(columns=_DENUE_COLS)
    for col in COLUMNAS_UNIVERSO:
        if col not in df.columns:
            df[col] = ""
    df = df[COLUMNAS_UNIVERSO].fillna("")
    for col in ("nombre", "razon_social", "actividad", "colonia", "municipio", "calle"):
        df[col] = df[col].astype(str).str.strip()
    df["lat"] = pd.to_numeric(df["lat"], errors="coerce")
    df["lon"] = pd.to_numeric(df["lon"], errors="coerce")
    df = df.dropna(subset=["lat", "lon"]).reset_index(drop=True)
    if df["id"].eq("").any() or df["id"].duplicated().any():
        df["id"] = [f"N{i}" for i in range(len(df))]
    return df


def filtrar_universo(denue: pd.DataFrame, giros: list[str], municipios: list[str]) -> pd.DataFrame:
    """Deja solo los giros y municipios elegidos y agrega la columna 'giro'."""
    df = denue
    giro = pd.Series("", index=df.index, dtype=object)
    for nombre in giros:
        prefijos = GIROS.get(nombre, ())
        if prefijos:
            giro[df["codigo_act"].str.startswith(prefijos) & giro.eq("")] = nombre
    df = df.assign(giro=giro)
    df = df[df["giro"].ne("")]
    if municipios:
        df = df[df["municipio"].isin(municipios)]
    return df.reset_index(drop=True)


# --------------------------------------------------------------------------
# Lectura de ventas
# --------------------------------------------------------------------------

def _a_numero(serie: pd.Series) -> pd.Series:
    if pd.api.types.is_numeric_dtype(serie):
        return serie.astype(float)
    limpio = serie.astype(str).str.replace(r"[^0-9.\-]", "", regex=True)
    return pd.to_numeric(limpio, errors="coerce")


def _a_fecha(serie: pd.Series, hoy: date) -> pd.Series:
    """Convierte a fecha. Si viene como texto prueba día/mes y mes/día y se
    queda con la lectura que deja menos fechas inválidas o futuras."""
    if pd.api.types.is_datetime64_any_dtype(serie):
        return pd.to_datetime(serie).dt.normalize()
    texto = serie.astype(str).str.strip()
    # Pista directa: un número mayor a 12 solo puede ser el día.
    partes = texto.str.extract(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.]\d{2,4}")
    primero = pd.to_numeric(partes[0], errors="coerce")
    segundo = pd.to_numeric(partes[1], errors="coerce")
    dia_al_inicio, dia_en_medio = bool((primero > 12).any()), bool((segundo > 12).any())

    def leer(dia_primero: bool) -> pd.Series:
        return pd.to_datetime(texto, errors="coerce", dayfirst=dia_primero, format="mixed")

    if dia_al_inicio != dia_en_medio:
        return leer(dia_al_inicio).dt.normalize()
    # Sin pista clara: la lectura con menos fechas inválidas o futuras; si empatan, día/mes.
    limite = pd.Timestamp(hoy) + pd.Timedelta(days=1)
    a, b = leer(True), leer(False)
    malas_a = int(a.isna().sum() + (a > limite).sum())
    malas_b = int(b.isna().sum() + (b > limite).sum())
    return (a if malas_a <= malas_b else b).dt.normalize()


def _buscar_col(columnas: list[str], claves: tuple[str, ...]) -> str | None:
    norm = {c: normalizar(c) for c in columnas}
    for clave in claves:  # coincidencia exacta primero
        for c, n in norm.items():
            if n == clave:
                return c
    for clave in claves:
        for c, n in norm.items():
            if clave in n.split():
                return c
    return None


def detectar_columnas(df: pd.DataFrame) -> dict[str, str | None]:
    """Adivina qué columna es fecha, cliente, vendedor y total."""
    cols = [str(c) for c in df.columns]
    return {
        "fecha": _buscar_col(cols, ("FECHA", "DATE", "DIA")),
        "cliente": _buscar_col(cols, ("CLIENTE", "NEGOCIO", "RAZON SOCIAL", "CUSTOMER")),
        "vendedor": _buscar_col(cols, ("VENDEDOR", "AGENTE", "REPRESENTANTE", "SELLER")),
        "total": _buscar_col(cols, ("TOTAL", "IMPORTE", "MONTO", "VENTA")),
    }


def armar_pedidos(df: pd.DataFrame, mapa: dict[str, str | None], hoy: date) -> pd.DataFrame:
    """Tabla estándar de pedidos: fecha, cliente, vendedor, total."""
    for campo in ("fecha", "cliente", "total"):
        if not mapa.get(campo):
            raise ValueError(f"Falta indicar la columna de {campo}.")
    out = pd.DataFrame({
        "fecha": _a_fecha(df[mapa["fecha"]], hoy),
        "cliente": df[mapa["cliente"]].astype(str).str.strip(),
        "vendedor": (
            df[mapa["vendedor"]].astype(str).str.strip()
            if mapa.get("vendedor") else "Sin vendedor"
        ),
        "total": _a_numero(df[mapa["total"]]),
    })
    out = out[out["cliente"].ne("") & out["cliente"].str.lower().ne("nan")]
    out = out.dropna(subset=["fecha", "total"])
    out.loc[out["vendedor"].isin(["", "nan", "None"]), "vendedor"] = "Sin vendedor"
    return out.sort_values("fecha").reset_index(drop=True)


def _hoja(libro: dict[str, pd.DataFrame], palabra: str) -> str | None:
    nombres = list(libro)
    preferidas = [n for n in nombres if normalizar(n).replace(" ", "") == "APP" + palabra]
    if preferidas:
        return preferidas[0]
    con = [n for n in nombres if palabra in normalizar(n)]
    return con[0] if con else None


def leer_ventas_libro(libro: dict[str, pd.DataFrame], hoy: date):
    """Lee un libro con hojas de pedidos, clientes y vendedores (formato CRM).

    Devuelve (pedidos, alias) donde alias es {cliente: [nombres alternos]}.
    Si el libro no trae hoja de pedidos devuelve (None, {}).
    """
    h_ped = _hoja(libro, "PEDIDOS")
    if not h_ped:
        return None, {}
    ped = libro[h_ped].copy()
    mapa = detectar_columnas(ped)
    if not (mapa["fecha"] and mapa["cliente"] and mapa["total"]):
        return None, {}

    alias: dict[str, list[str]] = {}
    h_cli = _hoja(libro, "CLIENTES")
    if h_cli:
        cli = libro[h_cli].fillna("").astype(str)
        cols = list(cli.columns)
        c_id = _buscar_col(cols, ("ID",))
        c_com = _buscar_col(cols, ("NOMBRE COMERCIAL", "COMERCIAL", "NOMBRE"))
        c_raz = _buscar_col(cols, ("RAZON SOCIAL", "RAZON"))
        if c_id and (c_com or c_raz):
            nombres = {}
            for _, fila in cli.iterrows():
                com = fila[c_com].strip() if c_com else ""
                raz = fila[c_raz].strip() if c_raz else ""
                visible = com or raz
                if not visible:
                    continue
                nombres[fila[c_id].strip()] = visible
                alias.setdefault(visible, [])
                for n in (com, raz):
                    if n and n not in alias[visible]:
                        alias[visible].append(n)
            col = mapa["cliente"]
            ped[col] = ped[col].astype(str).str.strip().map(lambda v: nombres.get(v, v))

    h_ven = _hoja(libro, "VENDEDORES")
    if h_ven and mapa["vendedor"]:
        ven = libro[h_ven].fillna("").astype(str)
        cols = list(ven.columns)
        c_id = _buscar_col(cols, ("ID",))
        c_nom = _buscar_col(cols, ("NOMBRE",))
        if c_id and c_nom:
            nombres = dict(zip(ven[c_id].str.strip(), ven[c_nom].str.strip()))
            col = mapa["vendedor"]
            ped[col] = ped[col].astype(str).str.strip().map(lambda v: nombres.get(v) or v)

    pedidos = armar_pedidos(ped, mapa, hoy)
    for c in pedidos["cliente"].unique():
        alias.setdefault(c, [c])
        if c not in alias[c]:
            alias[c].insert(0, c)
    return pedidos, alias


# --------------------------------------------------------------------------
# Empate de clientes contra el DENUE
# --------------------------------------------------------------------------

_LEGALES = {"SA", "CV", "SAPI", "SAS", "SC", "RL", "SRL", "SPR", "AC"}
_GENERICAS = {
    "RESTAURANTE", "RESTAURANT", "BAR", "CAFE", "CAFETERIA", "TAQUERIA", "HOTEL",
    "CANTINA", "ABARROTES", "TIENDA", "VINOS", "LICORES", "VINATERIA", "CERVECERIA",
    "COCINA", "MARISCOS", "MISCELANEA", "SUCURSAL", "EL", "LA", "LOS", "LAS", "DE",
    "DEL", "Y", "E", "EN",
}


def normalizar(texto) -> str:
    """Mayúsculas, sin acentos ni signos."""
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).upper()
    t = t.replace(".", "")
    t = re.sub(r"[^A-Z0-9Ñ ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def nucleo(texto) -> str:
    """Nombre sin palabras genéricas ni sufijos legales ('BAR LA OFICINA SA DE CV' -> 'OFICINA')."""
    tokens = [t for t in normalizar(texto).split() if t not in _LEGALES]
    fuertes = [t for t in tokens if t not in _GENERICAS]
    return " ".join(fuertes or tokens)


def _sirve(n: str) -> bool:
    return len(n.replace(" ", "")) >= 4


def empatar_clientes(alias: dict[str, list[str]], universo: pd.DataFrame, exigencia: int = 85) -> pd.DataFrame:
    """Busca cada cliente en el universo de negocios por parecido de nombre.

    Similitud = 70% coincidencia de palabras + 30% parecido letra a letra.
    Devuelve una fila por cliente: cliente, id, negocio, colonia, municipio,
    similitud y 'ok' (True si alcanzó la exigencia).
    """
    columnas = ["cliente", "id", "negocio", "colonia", "municipio", "similitud", "ok", "nota"]
    if universo.empty or not alias:
        return pd.DataFrame(columns=columnas)

    listas = {
        "nombre": [nucleo(v) for v in universo["nombre"]],
        "razon_social": [nucleo(v) for v in universo["razon_social"]],
    }
    filas = []
    for cliente, nombres in alias.items():
        mejor = None  # (similitud, posición)
        for nombre in nombres or [cliente]:
            q = nucleo(nombre)
            if not _sirve(q):
                continue
            for lista in listas.values():
                for cand, palabras, pos in process.extract(
                    q, lista, scorer=fuzz.token_set_ratio, score_cutoff=75, limit=8
                ):
                    if not _sirve(cand):
                        continue
                    sim = 0.7 * palabras + 0.3 * fuzz.ratio(q, cand)
                    if mejor is None or sim > mejor[0]:
                        mejor = (sim, pos)
        if mejor is None or mejor[0] < exigencia:
            filas.append([cliente, "", "", "", "", round(mejor[0]) if mejor else 0, False, ""])
        else:
            n = universo.iloc[mejor[1]]
            filas.append([cliente, n["id"], n["nombre"], n["colonia"], n["municipio"], round(mejor[0]), True, ""])
    res = pd.DataFrame(filas, columns=columnas)
    return _un_cliente_por_negocio(res)


def _un_cliente_por_negocio(res: pd.DataFrame) -> pd.DataFrame:
    """Si varios clientes empatan con el mismo negocio del directorio (p. ej. sucursales
    de una cadena), solo el de mejor parecido conserva el empate; los demás quedan como
    'posible sucursal' y se pueden activar a mano."""
    res = res.copy()
    ok = res[res["ok"]]
    for _, grupo in ok.groupby("id"):
        if len(grupo) < 2:
            continue
        # mejor parecido; a igualdad, el nombre más parecido en longitud al del directorio
        orden = grupo.assign(_d=(grupo["cliente"].str.len() - grupo["negocio"].str.len()).abs())
        orden = orden.sort_values(["similitud", "_d", "cliente"], ascending=[False, True, True])
        ganador = orden.iloc[0]
        for idx in orden.index[1:]:
            res.loc[idx, "ok"] = False
            res.loc[idx, "nota"] = f"Posible sucursal de «{ganador['cliente']}»"
    return res


def buscar_en_directorio(texto: str, universo: pd.DataFrame, n: int = 8) -> pd.DataFrame:
    """Los negocios del directorio más parecidos a un texto (para empatar a mano)."""
    columnas = ["id", "nombre", "colonia", "municipio", "actividad", "similitud"]
    q = nucleo(texto)
    if universo.empty or not q:
        return pd.DataFrame(columns=columnas)
    nombres = [nucleo(v) for v in universo["nombre"]]
    puntaje = np.array([0.6 * fuzz.token_set_ratio(q, c) + 0.4 * fuzz.partial_ratio(q, c) if c else 0.0 for c in nombres])
    orden = np.argsort(-puntaje)[:n]
    out = universo.iloc[orden][["id", "nombre", "colonia", "municipio", "actividad"]].copy()
    out["similitud"] = np.round(puntaje[orden]).astype(int)
    return out.reset_index(drop=True)


# --------------------------------------------------------------------------
# Tipo de cliente
# --------------------------------------------------------------------------

VERSION_EMPATE = 3  # súbelo cuando cambie la lógica del empate (invalida la memoria de la app)
TIPOS_CLIENTE = ["Negocio", "Persona", "Corporativo", "Evento", "Interno", "Por revisar"]
TIPOS_DEFAULT = ["Negocio", "Persona", "Corporativo", "Evento", "Por revisar"]  # "Interno" no cuenta
_CORPORATIVOS = ("LIVERPOOL",)


def _es_nombre_interno(palabras: list[str], interno: str) -> bool:
    """True si cada palabra del nombre interno aparece (casi igual) en el cliente."""
    toks = interno.split()
    if len(toks) < 2:
        return " ".join(palabras) == interno
    libres = list(palabras)
    for t in toks:
        mejor = max(libres, key=lambda p: fuzz.ratio(t, p), default=None)
        if mejor is None or fuzz.ratio(t, mejor) < 80:
            return False
        libres.remove(mejor)
    return True


def clasificar_clientes(empate: pd.DataFrame, internos: list[str]) -> dict[str, str]:
    """Propone un tipo para cada cliente (el usuario lo puede corregir).

    Interno: se parece a un vendedor o a un nombre interno. Corporativo: palabras
    clave (p. ej. Liverpool). Evento: empieza con 'Evento' o 'Cata'. Negocio: empató con
    el directorio. El resto queda 'Por revisar'.
    """
    internos_n = [normalizar(i) for i in internos if str(i).strip()]
    tipos: dict[str, str] = {}
    for _, f in empate.iterrows():
        nombre = normalizar(f["cliente"])
        palabras = nombre.split()
        if any(_es_nombre_interno(palabras, i) for i in internos_n):
            tipos[f["cliente"]] = "Interno"
        elif any(p in palabras for p in _CORPORATIVOS):
            tipos[f["cliente"]] = "Corporativo"
        elif palabras and palabras[0] in ("EVENTO", "CATA"):
            tipos[f["cliente"]] = "Evento"
        elif f["ok"] or f.get("nota"):  # empatado, o sucursal de uno empatado
            tipos[f["cliente"]] = "Negocio"
        else:
            tipos[f["cliente"]] = "Por revisar"
    return tipos


# --------------------------------------------------------------------------
# Radar de prospectos
# --------------------------------------------------------------------------

def distancia_min_km(lat, lon, lat_c, lon_c, bloque: int = 2000):
    """Distancia (km) de cada punto al cliente más cercano y cuál cliente es."""
    lat, lon = np.asarray(lat, float), np.asarray(lon, float)
    lat_c, lon_c = np.asarray(lat_c, float), np.asarray(lon_c, float)
    n = len(lat)
    if len(lat_c) == 0 or n == 0:
        return np.full(n, np.nan), np.full(n, -1)
    radio = 6371.0088
    la, lo = np.radians(lat), np.radians(lon)
    lac, loc = np.radians(lat_c), np.radians(lon_c)
    dist, cual = np.empty(n), np.empty(n, dtype=int)
    for i in range(0, n, bloque):
        dla = la[i:i + bloque, None] - lac[None, :]
        dlo = lo[i:i + bloque, None] - loc[None, :]
        a = np.sin(dla / 2) ** 2 + np.cos(la[i:i + bloque, None]) * np.cos(lac[None, :]) * np.sin(dlo / 2) ** 2
        d = 2 * radio * np.arcsin(np.sqrt(np.clip(a, 0, 1)))
        cual[i:i + bloque] = d.argmin(axis=1)
        dist[i:i + bloque] = d.min(axis=1)
    return dist, cual


def _comparten_marca(a: str, b: str, largo: int = 5) -> bool:
    """¿Dos nombres comparten una palabra distintiva (mismo arranque de ≥5 letras)? 'BOCANITA' y 'BOCANA' sí."""
    for x in nucleo(a).split():
        for y in nucleo(b).split():
            if len(x) >= largo and len(y) >= largo and x[:largo] == y[:largo]:
                return True
    return False


PESOS_DEFAULT = {"giro": 40, "tamano": 20, "cercania": 25, "contacto": 15}


def calcular_radar(
    universo: pd.DataFrame,
    ids_cliente: dict[str, float],
    pesos: dict[str, float] | None = None,
    ids_modelo: set[str] | None = None,
) -> pd.DataFrame:
    """Ordena los negocios donde NO estás por parecido con tus clientes.

    ids_cliente: {id del negocio: venta acumulada del cliente}. La venta pondera
    el parecido: el giro de tus mejores clientes pesa más.
    ids_modelo: subconjunto de clientes de los que aprende el radar (los que el usuario
    considera «el cliente ideal»). Por defecto, todos.

    El puntaje (0-100) es un índice de parecido, NO una probabilidad de compra.
    """
    pesos = {**PESOS_DEFAULT, **(pesos or {})}
    u = universo.copy()
    u["es_cliente"] = u["id"].isin(ids_cliente.keys())
    # Aprende solo de los clientes modelo (por defecto, todos), pero nunca propone a un cliente actual
    modelo = set(ids_modelo) & set(ids_cliente) if ids_modelo else set(ids_cliente)
    cli = u[u["id"].isin(modelo)]
    pro = u[~u["es_cliente"]].copy()
    # El directorio trae negocios sin nombre real («… SIN NOMBRE») y oficinas administrativas de cadenas: no se pueden visitar, fuera del radar
    pro = pro[~pro["nombre"].astype(str).str.upper().str.contains("SIN NOMBRE|OFICINAS ADMINISTRATIVAS", regex=True)]
    if pro.empty:
        return pro.assign(puntaje=[], motivo=[], km_cliente=[])

    hay_clientes = not cli.empty
    if hay_clientes:
        peso_cli = cli["id"].map(ids_cliente).fillna(0).clip(lower=0) + 1.0

        def afinidad(col: str) -> pd.Series:
            parte = peso_cli.groupby(cli[col].values).sum()
            parte = parte / parte.max()
            return pro[col].map(parte).fillna(0.0).astype(float)

        s_giro = afinidad("actividad")
        s_tam = afinidad("tamano")
        km, cual = distancia_min_km(pro["lat"], pro["lon"], cli["lat"], cli["lon"])
        s_cerca = pd.Series(np.exp(-km / 1.5), index=pro.index)
        pro["km_cliente"] = np.round(km, 2)
        pro["cliente_cercano"] = cli["nombre"].to_numpy()[cual]
        cerca = pro["km_cliente"].to_numpy() <= 0.15
        pro["sucursal_de"] = [
            c if ok and _comparten_marca(n, c) else ""
            for ok, n, c in zip(cerca, pro["nombre"], pro["cliente_cercano"])
        ]
        n_giro = cli.groupby("actividad").size()
        pro["clientes_mismo_giro"] = pro["actividad"].map(n_giro).fillna(0).astype(int)
    else:
        s_giro = s_tam = s_cerca = pd.Series(0.0, index=pro.index)
        pro["km_cliente"] = np.nan
        pro["cliente_cercano"] = ""
        pro["sucursal_de"] = ""
        pro["clientes_mismo_giro"] = 0
        pesos = {**pesos, "giro": 0, "tamano": 0, "cercania": 0}

    tiene_tel = pro["telefono"].astype(str).str.strip().ne("")
    tiene_web = pro["correo"].astype(str).str.strip().ne("") | pro["web"].astype(str).str.strip().ne("")
    s_contacto = tiene_tel.astype(float) * 0.5 + tiene_web.astype(float) * 0.5

    total = sum(pesos.values()) or 1.0
    pro["puntaje"] = np.round(
        100 * (
            pesos["giro"] * s_giro + pesos["tamano"] * s_tam
            + pesos["cercania"] * s_cerca + pesos["contacto"] * s_contacto
        ) / total,
        1,
    )

    def motivo(f) -> str:
        partes = []
        if f["clientes_mismo_giro"] > 0:
            partes.append(f"mismo giro que {f['clientes_mismo_giro']} clientes")
        if pd.notna(f["km_cliente"]) and f["km_cliente"] <= 1.0:
            partes.append(f"a {int(round(f['km_cliente'] * 1000, -1))} m de {f['cliente_cercano']}")
        if str(f["telefono"]).strip():
            partes.append("con teléfono")
        return " · ".join(partes) or "sin señales fuertes"

    pro["motivo"] = pro.apply(motivo, axis=1)
    pro["mapa"] = (
        "https://www.google.com/maps/search/?api=1&query="
        + pro["lat"].round(6).astype(str) + "," + pro["lon"].round(6).astype(str)
    )
    return pro.sort_values(["puntaje", "nombre"], ascending=[False, True]).reset_index(drop=True)


# --------------------------------------------------------------------------
# Perfil del cliente al que se quiere llegar
# --------------------------------------------------------------------------

# Palabras de negocios populares o de paso; el perfil «Exclusivo» las deja fuera
def _componentes_fold(cli: pd.DataFrame, pro: pd.DataFrame, ids_cliente: dict[str, float]) -> np.ndarray:
    """Las 4 señales (giro, tamaño, cercanía, contacto), de 0 a 1, de cada negocio de `pro`."""
    peso_cli = cli["id"].map(ids_cliente).fillna(0).clip(lower=0) + 1.0

    def afinidad(col: str) -> np.ndarray:
        parte = peso_cli.groupby(cli[col].values).sum()
        parte = parte / parte.max()
        return pro[col].map(parte).fillna(0.0).to_numpy(float)

    km, _ = distancia_min_km(pro["lat"], pro["lon"], cli["lat"], cli["lon"])
    tel = pro["telefono"].astype(str).str.strip().ne("").to_numpy(float)
    web = (pro["correo"].astype(str).str.strip().ne("") | pro["web"].astype(str).str.strip().ne("")).to_numpy(float)
    return np.column_stack([afinidad("actividad"), afinidad("tamano"), np.exp(-np.asarray(km) / 1.5), 0.5 * tel + 0.5 * web])


_CLAVES_PESO = ["giro", "tamano", "cercania", "contacto"]


def backtest_radar(universo: pd.DataFrame, ids_cliente: dict[str, float], rejilla=(0, 20, 40, 60)) -> dict | None:
    """Mide qué tan bien acierta el radar: se esconde cada cliente, se arma el radar con los demás
    y se ve en qué lugar quedó el escondido entre todos los negocios donde no vendes.

    Devuelve, para los pesos actuales y para la mejor combinación de una rejilla:
    mediana del percentil (0 % = primerísimo, 50 % = azar), % de clientes que caen en el top 10 % y 20 %.
    """
    ids = [i for i in ids_cliente if i in set(universo["id"])]
    if len(ids) < 6:
        return None
    pos = np.full(len(ids), -1)
    folds = []
    for k, h in enumerate(ids):
        modelo = set(ids) - {h}
        cli = universo[universo["id"].isin(modelo)]
        pro = universo[~universo["id"].isin(modelo)].reset_index(drop=True)
        folds.append(_componentes_fold(cli, pro, ids_cliente))
        pos[k] = int(pro.index[pro["id"] == h][0])

    def evaluar(w: np.ndarray) -> np.ndarray:
        out = []
        for comp, p in zip(folds, pos):
            sc = comp @ w
            # percentil con empates a la mitad: 0 = el escondido quedó primero
            out.append(((sc > sc[p]).sum() + 0.5 * ((sc == sc[p]).sum() - 1)) / (len(sc) - 1))
        return np.array(out)

    def resumen(w: np.ndarray) -> dict:
        pct = evaluar(w)
        return {
            "pesos": {k: int(v) for k, v in zip(_CLAVES_PESO, w)},
            "mediana_percentil": float(np.median(pct) * 100),
            "top10": float((pct <= 0.10).mean() * 100),
            "top20": float((pct <= 0.20).mean() * 100),
        }

    actual = resumen(np.array([PESOS_DEFAULT[k] for k in _CLAVES_PESO], float))
    mejor, mejor_clave = None, None
    for w in itertools.product(rejilla, repeat=4):
        if sum(w) == 0:
            continue
        pct = evaluar(np.array(w, float))
        clave = (-(pct <= 0.20).mean(), np.median(pct))
        if mejor_clave is None or clave < mejor_clave:
            mejor, mejor_clave = np.array(w, float), clave
    return {"n": len(ids), "actual": actual, "mejor": resumen(mejor)}


PALABRAS_POPULARES = (
    "TAQUERIA, TACOS, TORTAS, FONDA, COCINA ECONOMICA, ANTOJITOS, LONCHERIA, CENADURIA, "
    "POLLO, HAMBURGUESAS, COMIDA CORRIDA, BIRRIA, PAN, ABARROTES, MINISUPER, KIOSKO, OXXO"
)


def tamano_num(t: str) -> int:
    """Límite inferior del estrato de personal ocupado ('11 a 30 personas' -> 11)."""
    m = re.search(r"\d+", str(t))
    return int(m.group()) if m else 0


def _palabras(texto: str) -> list[str]:
    return [normalizar(p) for p in re.split(r"[,;\n]", texto or "") if normalizar(p)]


def aplicar_perfil(radar: pd.DataFrame, perfil: dict) -> pd.DataFrame:
    """Filtra el radar según el cliente al que se quiere llegar.

    Claves (todas opcionales): tamano_min (int), actividades, colonias_incluir,
    colonias_excluir, excluir_palabras (texto), incluir_palabras (texto), con_contacto (bool).
    """
    r = radar
    if r.empty:
        return r
    if perfil.get("ocultar_sucursales", True) and "sucursal_de" in r:
        r = r[r["sucursal_de"].eq("")]  # sucursales de tus clientes: no son prospectos nuevos
    if perfil.get("tamano_min"):
        r = r[r["tamano"].map(tamano_num) >= int(perfil["tamano_min"])]
    if perfil.get("actividades"):
        r = r[r["actividad"].isin(perfil["actividades"])]
    if perfil.get("colonias_incluir"):
        r = r[r["colonia"].isin(perfil["colonias_incluir"])]
    if perfil.get("colonias_excluir"):
        r = r[~r["colonia"].isin(perfil["colonias_excluir"])]
    texto = (r["nombre"].astype(str) + " " + r["razon_social"].astype(str) + " " + r["actividad"].astype(str)).map(normalizar)
    excluir = _palabras(perfil.get("excluir_palabras", ""))
    if excluir and len(r):
        patron = "|".join(rf"\b{re.escape(p)}\b" for p in excluir)
        r = r[~texto.loc[r.index].str.contains(patron, regex=True)]
    incluir = _palabras(perfil.get("incluir_palabras", ""))
    if incluir and len(r):
        patron = "|".join(rf"\b{re.escape(p)}\b" for p in incluir)
        r = r[texto.loc[r.index].str.contains(patron, regex=True)]
    if perfil.get("con_contacto") and len(r):
        r = r[r["telefono"].astype(str).str.strip().ne("") | r["correo"].astype(str).str.strip().ne("")
              | r["web"].astype(str).str.strip().ne("")]
    return r.reset_index(drop=True)


# --------------------------------------------------------------------------
# Ficha de clientes y alertas
# --------------------------------------------------------------------------

def ficha_clientes(pedidos: pd.DataFrame, hoy: date, monto_minimo: float = 0.0) -> pd.DataFrame:
    """Una fila por cliente: antigüedad, frecuencia, volumen, ritmo y tendencia.

    - Frecuencia: días promedio entre compras (fechas distintas).
    - Ritmo: compara los días sin comprar contra la frecuencia PROPIA del cliente.
    - Tendencia: venta de la ventana reciente contra la ventana anterior. La
      ventana es 3 veces su frecuencia (mínimo 90 días, máximo 365).
    - Con menos de 3 compras no hay ritmo ni tendencia: es cliente nuevo.
    """
    cols = [
        "cliente", "primera_compra", "ultima_compra", "antiguedad_meses", "compras",
        "frecuencia_dias", "ticket_promedio", "venta_total", "dias_sin_comprar",
        "ritmo", "ventana_dias", "venta_reciente", "venta_anterior", "cambio_pct",
        "tendencia", "cambio_vs_anio_pct",
    ]
    p = pedidos[pedidos["total"] >= monto_minimo]
    p = p[p["fecha"] <= pd.Timestamp(hoy)]
    if p.empty:
        return pd.DataFrame(columns=cols)
    hoy_ts = pd.Timestamp(hoy)
    filas = []
    for cliente, g in p.groupby("cliente", sort=True):
        fechas = np.sort(g["fecha"].unique())
        compras = len(fechas)
        primera, ultima = pd.Timestamp(fechas[0]), pd.Timestamp(fechas[-1])
        venta = float(g["total"].sum())
        frecuencia = (ultima - primera).days / (compras - 1) if compras >= 2 else np.nan
        sin_comprar = (hoy_ts - ultima).days

        if compras < 3:
            ritmo = "Nuevo"
        else:
            razon = sin_comprar / max(frecuencia, 1)
            ritmo = "Al corriente" if razon <= 1.5 else ("Atrasado" if razon <= 3 else "Inactivo")

        ventana = int(min(365, max(90, round(3 * frecuencia)))) if compras >= 2 else 90
        ini_rec = hoy_ts - pd.Timedelta(days=ventana)
        ini_ant = hoy_ts - pd.Timedelta(days=2 * ventana)
        v_rec = float(g.loc[g["fecha"] > ini_rec, "total"].sum())
        v_ant = float(g.loc[(g["fecha"] > ini_ant) & (g["fecha"] <= ini_rec), "total"].sum())
        cambio = (v_rec / v_ant - 1) * 100 if v_ant > 0 else np.nan

        if compras < 3:
            tendencia = "Sin historial"
        elif primera > ini_ant:
            tendencia = "Sin historial"  # no cubre las dos ventanas completas
        elif v_rec == 0 and v_ant == 0:
            tendencia = "Sin compras recientes"
        elif v_ant == 0:
            tendencia = "Subiendo"
        elif cambio >= 20:
            tendencia = "Subiendo"
        elif cambio <= -20:
            tendencia = "Bajando"
        else:
            tendencia = "Estable"

        # Mismo periodo del año anterior (quita el efecto de temporada)
        ini_aa, fin_aa = ini_rec - pd.Timedelta(days=365), hoy_ts - pd.Timedelta(days=365)
        if primera <= ini_aa:
            v_aa = float(g.loc[(g["fecha"] > ini_aa) & (g["fecha"] <= fin_aa), "total"].sum())
            cambio_aa = (v_rec / v_aa - 1) * 100 if v_aa > 0 else np.nan
        else:
            cambio_aa = np.nan

        filas.append([
            cliente, primera, ultima, round((hoy_ts - primera).days / 30.44, 1), compras,
            round(frecuencia, 1) if compras >= 2 else np.nan, round(venta / len(g), 2),
            round(venta, 2), sin_comprar, ritmo, ventana, round(v_rec, 2), round(v_ant, 2),
            round(cambio, 1) if not np.isnan(cambio) else np.nan, tendencia,
            round(cambio_aa, 1) if not np.isnan(cambio_aa) else np.nan,
        ])
    return pd.DataFrame(filas, columns=cols)


# --------------------------------------------------------------------------
# Tablero de vendedores
# --------------------------------------------------------------------------

def atribucion_clientes(pedidos: pd.DataFrame, monto_minimo: float = 0.0) -> pd.DataFrame:
    """Quién consiguió a cada cliente: el vendedor de su PRIMER pedido.

    'ganado' es True cuando el cliente ya compró en 2 fechas distintas o más;
    una sola compra todavía no cuenta como cliente ganado.
    """
    p = pedidos[pedidos["total"] >= monto_minimo].sort_values("fecha", kind="stable")
    if p.empty:
        return pd.DataFrame(columns=["cliente", "vendedor", "primera_compra", "compras", "venta_total", "ganado"])
    primero = p.groupby("cliente", sort=True).first()
    resumen = p.groupby("cliente", sort=True).agg(
        compras=("fecha", "nunique"), venta_total=("total", "sum")
    )
    out = pd.DataFrame({
        "cliente": primero.index,
        "vendedor": primero["vendedor"].to_numpy(),
        "primera_compra": primero["fecha"].to_numpy(),
        "compras": resumen["compras"].to_numpy(),
        "venta_total": resumen["venta_total"].round(2).to_numpy(),
    })
    out["ganado"] = out["compras"] >= 2
    return out.sort_values("primera_compra", ascending=False).reset_index(drop=True)


def tablero_vendedores(
    pedidos: pd.DataFrame, hoy: date, desde: date | None = None, monto_minimo: float = 0.0
) -> pd.DataFrame:
    """Resultados por vendedor en el periodo [desde, hoy]."""
    cols = ["vendedor", "venta", "pedidos", "ticket_promedio", "clientes_atendidos",
            "clientes_nuevos", "clientes_ganados"]
    p = pedidos[(pedidos["total"] >= monto_minimo) & (pedidos["fecha"] <= pd.Timestamp(hoy))]
    atrib = atribucion_clientes(p, monto_minimo)
    if desde is not None:
        enp = p[p["fecha"] >= pd.Timestamp(desde)]
        atrib_p = atrib[atrib["primera_compra"] >= pd.Timestamp(desde)]
    else:
        enp, atrib_p = p, atrib
    if enp.empty:
        return pd.DataFrame(columns=cols)
    base = enp.groupby("vendedor").agg(
        venta=("total", "sum"), pedidos=("total", "size"), clientes_atendidos=("cliente", "nunique")
    )
    base["ticket_promedio"] = base["venta"] / base["pedidos"]
    base["clientes_nuevos"] = atrib_p.groupby("vendedor").size()
    base["clientes_ganados"] = atrib_p[atrib_p["ganado"]].groupby("vendedor").size()
    base = base.fillna({"clientes_nuevos": 0, "clientes_ganados": 0})
    base[["clientes_nuevos", "clientes_ganados"]] = base[["clientes_nuevos", "clientes_ganados"]].astype(int)
    base[["venta", "ticket_promedio"]] = base[["venta", "ticket_promedio"]].round(2)
    return base.reset_index()[cols].sort_values("venta", ascending=False).reset_index(drop=True)


# --------------------------------------------------------------------------
# Datos de ejemplo (ficticios)
# --------------------------------------------------------------------------

_ACT_DEMO = [
    ("722511", "Restaurantes con servicio de preparación de alimentos a la carta o de comida corrida", "Restaurante", 0.30),
    ("722514", "Restaurantes con servicio de preparación de tacos y tortas", "Taquería", 0.22),
    ("722515", "Cafeterías, fuentes de sodas, neverías, refresquerías y similares", "Cafetería", 0.16),
    ("722412", "Bares, cantinas y similares", "Bar", 0.14),
    ("461211", "Comercio al por menor de vinos y licores", "Vinos y Licores", 0.10),
    ("721111", "Hoteles con otros servicios integrados", "Hotel", 0.08),
]
_TAM_DEMO = ["0 a 5 personas", "6 a 10 personas", "11 a 30 personas", "31 a 50 personas"]


def demo_denue(n: int = 700, semilla: int = 7) -> pd.DataFrame:
    """Negocios inventados alrededor de un centro urbano. Nada aquí es real."""
    rng = np.random.default_rng(semilla)
    centros = [(22.1520, -100.9760), (22.1420, -101.0150), (22.1650, -100.9950),
               (22.1300, -100.9500), (22.1800, -101.0300), (22.1100, -100.9900)]
    colonias = [f"Colonia Ejemplo {c}" for c in "ABCDEF"]
    probs = np.array([a[3] for a in _ACT_DEMO])
    filas = []
    for i in range(n):
        a = _ACT_DEMO[rng.choice(len(_ACT_DEMO), p=probs / probs.sum())]
        z = int(rng.integers(len(centros)))
        tam = _TAM_DEMO[rng.choice(4, p=[0.5, 0.25, 0.18, 0.07])]
        filas.append({
            "id": f"DEMO{i:04d}",
            "nombre": f"{a[2]} Ejemplo {i + 1:03d}",
            "razon_social": "",
            "codigo_act": a[0],
            "actividad": a[1],
            "tamano": tam,
            "calle": f"Calle Ejemplo {int(rng.integers(1, 60))}",
            "numero": str(int(rng.integers(1, 900))),
            "colonia": colonias[z],
            "cp": "00000",
            "municipio": "Municipio Ejemplo",
            "telefono": "000 000 0000" if rng.random() < 0.45 else "",
            "correo": "",
            "web": "www.ejemplo.mx" if rng.random() < 0.15 else "",
            "lat": centros[z][0] + rng.normal(0, 0.006),
            "lon": centros[z][1] + rng.normal(0, 0.006),
        })
    return pd.DataFrame(filas)[COLUMNAS_UNIVERSO]


def demo_ventas(denue: pd.DataFrame, hoy: date, semilla: int = 11):
    """Ventas inventadas sobre los negocios de ejemplo. Devuelve (pedidos, alias)."""
    rng = np.random.default_rng(semilla)
    # Los clientes de ejemplo se concentran en restaurantes y bares medianos
    peso = np.where(denue["codigo_act"].isin(["722511", "722412"]), 6.0, 1.0)
    peso = peso * np.where(denue["tamano"].isin(_TAM_DEMO[1:3]), 3.0, 1.0)
    peso = peso * np.where(denue["colonia"].isin(["Colonia Ejemplo A", "Colonia Ejemplo C"]), 2.5, 1.0)
    elegidos = rng.choice(len(denue), size=min(45, len(denue)), replace=False, p=peso / peso.sum())
    vendedores = ["Vendedor A", "Vendedor B", "Vendedor C", "Vendedor D"]
    filas = []
    for k, pos in enumerate(elegidos):
        nombre = denue.iloc[pos]["nombre"]
        vendedor = vendedores[rng.choice(4, p=[0.35, 0.30, 0.20, 0.15])]
        ritmo = int(rng.integers(14, 55))
        ticket = float(rng.integers(15, 90) * 100)
        patron = rng.choice(["estable", "baja", "sube", "se_fue", "nuevo"], p=[0.45, 0.17, 0.15, 0.10, 0.13])
        inicio_dias = int(rng.integers(40, 70)) if patron == "nuevo" else int(rng.integers(200, 600))
        fecha = hoy - timedelta(days=inicio_dias)
        fin = hoy - timedelta(days=ritmo * 4) if patron == "se_fue" else hoy
        n_ped = 0
        while fecha <= fin and (patron != "nuevo" or n_ped < 2):
            avance = 1 - (hoy - fecha).days / max(inicio_dias, 1)  # 0 al inicio, 1 hoy
            factor = {"baja": 1.3 - 0.9 * avance, "sube": 0.6 + 0.9 * avance}.get(patron, 1.0)
            total = max(300.0, ticket * factor * float(rng.normal(1, 0.12)))
            quien = vendedor if rng.random() < 0.9 else vendedores[int(rng.integers(4))]
            filas.append([pd.Timestamp(fecha), nombre, quien, round(total, 2)])
            n_ped += 1
            salto = ritmo * (1.9 if patron == "baja" and avance > 0.6 else 1.0)
            fecha = fecha + timedelta(days=max(5, int(rng.normal(salto, ritmo * 0.15))))
        if k % 9 == 0:  # una muestra de monto simbólico
            filas.append([pd.Timestamp(hoy - timedelta(days=inicio_dias + 5)), nombre, vendedor, 50.0])
    pedidos = pd.DataFrame(filas, columns=["fecha", "cliente", "vendedor", "total"])
    pedidos = pedidos.sort_values("fecha").reset_index(drop=True)
    alias = {c: [c] for c in pedidos["cliente"].unique()}
    return pedidos, alias
