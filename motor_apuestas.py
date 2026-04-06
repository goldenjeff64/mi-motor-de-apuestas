import requests
import sqlite3
import numpy as np
from scipy.stats import poisson
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# ==========================================
# 1. CONFIGURACIÓN DE LA API (EXTRACCIÓN)
# ==========================================
# Reemplaza esto con tu llave de RapidAPI
API_KEY = "bdf04623d4mshded6a4dd2adae4fp1f3ab8jsnbff35e46eb69" 
HEADERS = {
    "X-RapidAPI-Key": API_KEY,
    "X-RapidAPI-Host": "free-api-live-football-data.p.rapidapi.com"
}
DB_NAME = "apuestas_deportivas.db"

# ==========================================
# 2. BASE DE DATOS (SQLITE)
# ==========================================
def inicializar_db():
    """Crea las tablas necesarias si no existen."""
    conexion = sqlite3.connect(DB_NAME)
    cursor = conexion.cursor()
    
    # Tabla base
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS historico_partidos (
            fixture_id INTEGER PRIMARY KEY,
            fecha TEXT,
            equipo_local TEXT,
            equipo_visita TEXT,
            goles_local INTEGER,
            goles_visita INTEGER
        )
    ''')
    
    # Tabla avanzada (xG)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS historico_avanzado (
            fixture_id INTEGER PRIMARY KEY,
            xg_local REAL,
            xg_visita REAL,
            tiros_local INTEGER,
            tiros_visita INTEGER,
            tiros_puerta_local INTEGER,
            tiros_puerta_visita INTEGER
        )
    ''')
    conexion.commit()
    return conexion

# ==========================================
# 3. MOTOR MATEMÁTICO (POISSON + xG + KELLY)
# ==========================================
def obtener_fuerza_xg(conexion, equipo, es_local):
    """Calcula el promedio de xG a favor y en contra de un equipo."""
    cursor = conexion.cursor()
    if es_local:
        cursor.execute('''
            SELECT AVG(ha.xg_local), AVG(ha.xg_visita)
            FROM historico_partidos hp
            JOIN historico_avanzado ha ON hp.fixture_id = ha.fixture_id
            WHERE hp.equipo_local = ?
        ''', (equipo,))
    else:
        cursor.execute('''
            SELECT AVG(ha.xg_visita), AVG(ha.xg_local)
            FROM historico_partidos hp
            JOIN historico_avanzado ha ON hp.fixture_id = ha.fixture_id
            WHERE hp.equipo_visita = ?
        ''', (equipo,))
        
    resultado = cursor.fetchone()
    if resultado[0] is None:
        return 1.0, 1.0 # Valores de seguridad si no hay historial
        
    return resultado[0], resultado[1]

def predecir_partido_xg(xg_favor_local, xg_contra_local, xg_favor_visita, xg_contra_visita, media_xg_liga):
    """Usa la distribución de Poisson para calcular probabilidades 1X2."""
    ataque_local = xg_favor_local / media_xg_liga
    defensa_local = xg_contra_local / media_xg_liga
    ataque_visita = xg_favor_visita / media_xg_liga
    defensa_visita = xg_contra_visita / media_xg_liga
    
    lambda_local = ataque_local * defensa_visita * media_xg_liga
    lambda_visita = ataque_visita * defensa_local * media_xg_liga
    
    prob_local = prob_empate = prob_visita = 0
    
    for goles_l in range(6):
        for goles_v in range(6):
            prob_marcador = poisson.pmf(goles_l, lambda_local) * poisson.pmf(goles_v, lambda_visita)
            if goles_l > goles_v:
                prob_local += prob_marcador
            elif goles_l == goles_v:
                prob_empate += prob_marcador
            else:
                prob_visita += prob_marcador
                
    return prob_local, prob_empate, prob_visita

def calcular_kelly(probabilidad_real, cuota_decimal, bankroll_actual, multiplicador_kelly=0.5):
    """Calcula el tamaño de la apuesta usando Kelly Fraccional."""
    b = cuota_decimal - 1.0      
    p = probabilidad_real        
    q = 1.0 - p                  
    
    kelly_puro = ((b * p) - q) / b
    
    if kelly_puro <= 0:
        return {
            "hay_valor": False,
            "ev_porcentaje": round(((p * cuota_decimal) - 1) * 100, 2),
            "porcentaje_apostar": 0.0,
            "monto_apostar": 0.0,
            "mensaje": "No apostar (Esperanza Matemática Negativa)"
        }
        
    kelly_ajustado = kelly_puro * multiplicador_kelly
    monto_exacto = bankroll_actual * kelly_ajustado
    
    return {
        "hay_valor": True,
        "ev_porcentaje": round(((p * cuota_decimal) - 1) * 100, 2),
        "porcentaje_apostar": round(kelly_ajustado * 100, 2),
        "monto_apostar": round(monto_exacto, 2),
        "mensaje": f"Apostar {round(kelly_ajustado * 100, 2)}% del bankroll"
    }

# ==========================================
# 4. API REST (FASTAPI PARA FLUTTER)
# ==========================================
# Inicializamos la base de datos al arrancar el servidor
inicializar_db()

app = FastAPI(title="Motor de Apuestas API")

# Permitir a Flutter conectarse sin bloqueos CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/api/v1/analizar")
def analizar_partido(local: str, visita: str, cuota_local: float, capital: float, media_liga: float = 1.4):
    """
    Endpoint principal. Flutter enviará los datos aquí y recibirá la recomendación.
    """
    conexion = sqlite3.connect(DB_NAME)
    
    try:
        # 1. Extraer xG histórico de SQLite
        xg_fav_L, xg_con_L = obtener_fuerza_xg(conexion, local, es_local=True)
        xg_fav_V, xg_con_V = obtener_fuerza_xg(conexion, visita, es_local=False)
        
        # 2. Calcular probabilidad real (Poisson)
        p_local, p_empate, p_visita = predecir_partido_xg(
            xg_fav_L, xg_con_L, xg_fav_V, xg_con_V, media_liga
        )
        
        # 3. Calcular tamaño de apuesta (Criterio de Kelly)
        recomendacion = calcular_kelly(p_local, cuota_local, capital, multiplicador_kelly=0.5)
        
        return {
            "partido": f"{local} vs {visita}",
            "estadisticas_modelo": {
                "xg_promedio_local": round(xg_fav_L, 2),
                "xg_promedio_visita": round(xg_fav_V, 2)
            },
            "probabilidades_calculadas": {
                "victoria_local": round(p_local * 100, 2),
                "empate": round(p_empate * 100, 2),
                "victoria_visita": round(p_visita * 100, 2)
            },
            "analisis_apuesta": recomendacion
        }
        
    finally:
        conexion.close()