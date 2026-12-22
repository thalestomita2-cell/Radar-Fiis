import io
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd
import requests
import streamlit as st

URL = "https://www.fundamentus.com.br/fii_resultado.php"
NUM = ["Cotação", "Dividend Yield", "P/VP", "Liquidez", "Qtd de imóveis", "Vacância Média"]

def ler_tabela(html):
    df = pd.read_html(io.StringIO(html), decimal=",", thousands=".")[0]
    for c in NUM:
        texto = df[c].astype(str).str.strip()
        pct = texto.str.endswith("%")
        if pct.any():
            texto = texto.str.rstrip("%").str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
        df[c] = pd.to_numeric(texto, errors="coerce")
    return df

def pontuar(df, liq_min):
    df = df[(df["Liquidez"] >= liq_min) & (df["P/VP"] > 0) & (df["Dividend Yield"] > 0)].copy()
    df["Segmento"] = df["Segmento"].fillna("Outros")
    g = df.groupby("Segmento")
    preco = g["P/VP"].rank(pct=True, ascending=False)      # menor P/VP, melhor
    renda = g["Dividend Yield"].rank(pct=True)
    liquidez = df["Liquidez"].rank(pct=True)
    tem_imovel = df["Qtd de imóveis"] > 0
    vaga = df["Vacância Média"].where(tem_imovel, 0).fillna(0)
    nota = 40 * preco + 30 * renda + 20 * liquidez + 10 * (1 - vaga.clip(0, 100) / 100)

    alertas = []
    for _, f in df.iterrows():
        a = []
        if f["Dividend Yield"] > 18: a.append("yield muito alto (risco ou pagamento não recorrente)")
        if f["P/VP"] < 0.7: a.append("desconto muito grande (investigue o motivo)")
        if f["Qtd de imóveis"] > 0 and f["Vacância Média"] > 15: a.append("vacância alta")
        if f["Qtd de imóveis"] == 1: a.append("um único imóvel")
        alertas.append("; ".join(a))
    df["Alertas"] = alertas
    df["Nota"] = (nota - 10 * df["Alertas"].str.count(";|yield|desconto|vacância|único").clip(0, 3)).clip(0, 100).round()
    return df.sort_values("Nota", ascending=False)

def selecionar(df):
    vaga_ok = (df["Qtd de imóveis"] == 0) | (df["Vacância Média"] <= 10)
    return df[(df["Alertas"] == "") & df["P/VP"].between(0.8, 1.05)
              & df["Dividend Yield"].between(8, 15) & vaga_ok]

@st.cache_data(ttl=3600)
def buscar_fiis():
    r = requests.get(URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    return ler_tabela(r.text), datetime.now(ZoneInfo("America/Sao_Paulo"))

@st.cache_data(ttl=3600)
def selic():
    r = requests.get("https://api.bcb.gov.br/dados/serie/bcdata.sgs.432/dados/ultimos/1?formato=json", timeout=30)
    r.raise_for_status()
    return float(r.json()[0]["valor"])

def main():
    st.set_page_config(page_title="Radar de FIIs", page_icon="🏢", layout="wide")
    st.title("Radar de FIIs")
    try:
        dados, hora = buscar_fiis()
        st.caption(f"Dados do Fundamentus, consultados em {hora:%d/%m/%Y %H:%M}")
    except Exception as e:
        st.warning(f"Não consegui acessar o Fundamentus ({e}). Salve a página {URL} e envie o arquivo.")
        arq = st.file_uploader("Página salva", type=["html", "htm"])
        if not arq: st.stop()
        dados = ler_tabela(arq.read().decode("latin-1"))

    liq = st.sidebar.number_input("Liquidez diária mínima (R$)", 0, value=500_000, step=100_000)
    df = pontuar(dados, liq)
    if df.empty:
        st.info("Nenhum fundo passou no filtro. Reduza a liquidez mínima.")
        st.stop()

    st.subheader("Como está o mercado")
    pvp, dy = df["P/VP"].median(), df["Dividend Yield"].median()
    a, b, c = st.columns(3)
    a.metric("P/VP mediano", f"{pvp:.2f}")
    b.metric("Dividend yield mediano", f"{dy:.1f}%")
    try:
        s = selic()
        c.metric("Selic meta", f"{s:.2f}%")
        ref = s * 0.85  # aproximação da Selic líquida de IR
        st.write(f"FIIs estão {'abaixo' if pvp < 1 else 'acima'} do valor patrimonial (mediana). "
                 f"O yield mediano está {'acima' if dy > ref else 'abaixo'} da Selic líquida aproximada ({ref:.1f}%).")
    except Exception:
        st.write("Selic indisponível no momento.")

    aba_top, aba_todos = st.tabs(["⭐ Melhores possibilidades", "Todos os fundos"])
    with aba_top:
        top = selecionar(df)
        st.caption(f"{len(top)} fundos sem alertas, com P/VP de 0,80 a 1,05, yield de 8% a 15% e vacância de até 10%.")
        cols = ["Papel", "Segmento", "Nota", "P/VP", "Dividend Yield", "Vacância Média", "Liquidez"]
        criterios = {
            "Equilíbrio": (top.groupby("Segmento").head(2), "Nota", False),
            "Preço": (top, "P/VP", True),
            "Renda": (top, "Dividend Yield", False),
            "Liquidez": (top, "Liquidez", False),
            "Vacância": (top[top["Qtd de imóveis"] > 0], "Vacância Média", True),
        }
        for aba, (base, col, asc) in zip(st.tabs(list(criterios)), criterios.values()):
            aba.dataframe(base.sort_values(col, ascending=asc).head(10)[cols], hide_index=True, width="stretch")
    with aba_todos:
        st.subheader(f"{len(df)} fundos analisados")
        seg = st.multiselect("Segmentos", sorted(df["Segmento"].unique()))
        if seg: df = df[df["Segmento"].isin(seg)]
        st.dataframe(df[["Papel", "Segmento", "Nota", "Cotação", "P/VP", "Dividend Yield", "Vacância Média", "Liquidez", "Alertas"]],
                     hide_index=True, width="stretch")
        st.caption("A nota compara cada fundo com os do mesmo segmento. É uma triagem, não uma recomendação de compra.")

if __name__ == "__main__":
    main()
