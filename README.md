# Picks Fútbol

Analizador local de partidos de fútbol con datos **gratuitos de Sofascore**: probabilidades de cada mercado, picks con valor, estadísticas de jugadores (tiros, tiros a puerta, faltas cometidas y recibidas, tarjetas, goles) y combinadas.

- Competiciones: Champions, Europa League, Conference, LaLiga, Premier, Serie A, Bundesliga, Ligue 1 y las que añadas en `config.ini`.
- Modelo: Poisson con corrección Dixon-Coles a partir de la clasificación en casa y fuera y del xG reciente, mezclado con las cuotas sin margen. Córners, tarjetas, faltas y tiros a puerta con binomial negativa sobre los últimos partidos.
- Solo necesita Python 3.9+ (y `curl_cffi`, que el `.bat` instala solo, para evitar bloqueos 403).

## Uso en Windows
1. Instala Python desde python.org marcando **Add python.exe to PATH**.
2. Doble clic en `Abrir Picks Futbol.bat`. Se abre en http://localhost:8765

Más detalles en `LEEME.txt`.

> Sofascore no tiene API oficial: la app usa la misma que su web. Úsala para uso personal y con calma. Ningún modelo garantiza ganancias: apuesta solo lo que puedas perder.
