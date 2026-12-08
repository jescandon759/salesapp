# Radar de cobertura (prototipo)

Prototipo en Streamlit para probar, antes del piloto, la lógica de la app de cobertura:

- **Cobertura:** en qué negocios de una zona ya está tu producto y en cuáles falta.
- **Radar:** los negocios donde falta, ordenados por parecido con tus clientes actuales.
- **Clientes:** antigüedad, cada cuánto compran, cuánto compran, y alertas de quién ya debió recomprar y de ventas que suben o bajan.
- **Vendedores:** qué vendedor consiguió a cuál cliente y cuánto lleva vendido.

No es la app final ni la versión para celular: sirve para comprobar si las recomendaciones y los números tienen sentido.

## Publicarla en Streamlit Community Cloud

1. Entra a https://share.streamlit.io y elige **Create app → Deploy a public app from GitHub**.
2. Repository: `jescandon759/salesapp` · Branch: `main` · Main file path: `streamlit_app.py`.
3. Presiona **Deploy**.

## Usarla con datos reales

1. **Negocios:** en la barra lateral elige «INEGI (DENUE) — descarga» y el estado. Si la descarga falla, baja el archivo
   del estado desde https://www.inegi.org.mx/app/descarga/?ti=6 (formato CSV) y súbelo con «Subir archivo del DENUE».
2. **Ventas:** sube el historial de pedidos.
   - Libro del CRM: en Google Sheets, *Archivo → Descargar → Microsoft Excel (.xlsx)*. La app reconoce las hojas de
     pedidos, clientes y vendedores.
   - Cualquier otra tabla (.xlsx o .csv) con fecha, cliente, vendedor y total: la app pide indicar cada columna.
3. Revisa la pestaña **Empate de clientes** y desmarca los empates equivocados.

## Privacidad

Los archivos que subes se procesan durante tu sesión y no se guardan. **No subas archivos de clientes o ventas a este
repositorio**: el `.gitignore` bloquea `.xlsx`, `.csv` y `.zip` para evitarlo.

## Límites conocidos

- El puntaje del radar es un índice de parecido, no una probabilidad de compra. Validarlo es el objetivo del piloto.
- El empate de clientes es por nombre y toma un solo negocio por cliente (no detecta todas las sucursales).
- El DENUE se actualiza por periodos: puede traer negocios cerrados y omitir los más nuevos.
- No se sabe qué marcas de la competencia hay en cada negocio; eso solo lo registra un vendedor en la visita.

## Archivos

- `streamlit_app.py` — la interfaz.
- `logica.py` — los cálculos (lectura de datos, empate, radar, ficha de clientes, vendedores).
- `requirements.txt` — librerías que instala Streamlit.
