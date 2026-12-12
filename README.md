# Picks Fútbol

Analizador local de partidos de fútbol con **fuentes gratuitas y oficiales**: probabilidades de cada mercado, comparador de cuotas entre casas, picks con valor y combinadas (también por cuota objetivo).

- **football-data.org**: partidos, resultados y clasificaciones (Champions, LaLiga, Premier, Serie A, Bundesliga, Ligue 1, Portugal, Holanda, Championship, Brasil).
- **football-data.co.uk**: estadísticas de cada partido (córners, tarjetas, faltas, tiros) para los mercados de equipo, sin clave.
- **ESPN** (datos públicos, sin clave): tiros, tiros a puerta, faltas y tarjetas por jugador de sus últimos partidos.
- **The Odds API**: cuotas de muchas casas, también de Europa League, Conference, LaLiga Hypermotion y Copa del Rey (500 créditos gratis al mes).
- **Modelo**: Poisson con corrección Dixon-Coles a partir de la clasificación en casa y fuera, mezclado con el consenso sin margen de las casas (Pinnacle si está disponible). Valor = probabilidad × mejor cuota − 1.
- Solo necesita Python 3.9+, sin librerías externas.

## Instalación en Windows
1. Descarga el repositorio (**Code → Download ZIP**) y descomprímelo.
2. Doble clic en **`Instalar Picks Futbol.bat`**: instala Python si falta, descarga la app en `C:\Users\<tú>\PicksFutbol`, te pide las dos claves gratuitas y crea el icono **Picks Futbol** en el escritorio.

Más detalles en `LEEME.txt`.

> Ningún modelo garantiza ganancias: apuesta solo lo que puedas perder.
