# Picks Fútbol

Analizador local de partidos de fútbol con datos **gratuitos de Sofascore**: probabilidades de cada mercado, picks con valor, estadísticas de jugadores (tiros, tiros a puerta, faltas cometidas y recibidas, tarjetas, goles) y combinadas.

- Competiciones: Champions, Europa League, Conference, LaLiga, Premier, Serie A, Bundesliga, Ligue 1 y las que añadas en `config.ini`.
- Modelo: Poisson con corrección Dixon-Coles a partir de la clasificación en casa y fuera y del xG reciente, mezclado con las cuotas sin margen. Córners, tarjetas, faltas y tiros a puerta con binomial negativa sobre los últimos partidos.
- Solo necesita Python 3.9+ (y `curl_cffi`, que el `.bat` instala solo, para evitar bloqueos 403).

## Instalación en Windows (un clic)
1. Descarga `Instalar Picks Futbol.bat` e `instalar.ps1` (o todo el repositorio con **Code → Download ZIP**).
2. Doble clic en **`Instalar Picks Futbol.bat`**. Instala Python si falta, el complemento `curl_cffi`, descarga la última versión de la app en `C:\Users\<tú>\PicksFutbol` y crea el icono **Picks Futbol** en el escritorio.
3. Abre la app con ese icono. Se abre en http://localhost:8765

Para actualizar la app más adelante, vuelve a ejecutar el instalador: conserva tu `config.ini`.

Más detalles en `LEEME.txt`.

> Sofascore no tiene API oficial: la app usa la misma que su web. Úsala para uso personal y con calma. Ningún modelo garantiza ganancias: apuesta solo lo que puedas perder.
