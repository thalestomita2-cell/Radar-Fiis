import io
from datetime import datetime
from zoneinfo import ZoneInfo
import altair as alt
import pandas as pd
import requests
import streamlit as st
import yfinance as yf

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

CARTEIRA = ["KNSC11", "MXRF11", "KNRI11", "VISC11", "KNCR11", "XPLG11", "BTCI11"]

def analisar(f, liq_min):
    pontos = []
    p, dy = f["P/VP"], f["Dividend Yield"]
    if p > 1.05: pontos.append((False, f"Preço: P/VP {p:.2f}, caro em relação ao patrimônio"))
    elif p < 0.8: pontos.append((False, f"Preço: P/VP {p:.2f}, desconto grande, investigue o motivo"))
    else: pontos.append((True, f"Preço: P/VP {p:.2f}, próximo do patrimônio"))
    if dy > 15: pontos.append((False, f"Renda: yield de {dy:.1f}%, alto demais, pode não se repetir"))
    elif dy < 8: pontos.append((False, f"Renda: yield de {dy:.1f}%, baixo"))
    else: pontos.append((True, f"Renda: yield de {dy:.1f}% em 12 meses"))
    if f["Qtd de imóveis"] > 0:
        v = f["Vacância Média"]
        pontos.append((v <= 10, f"Vacância: {v:.1f}%"))
    l = f["Liquidez"]
    pontos.append((l >= liq_min, f"Liquidez: R$ {l:,.0f} por dia".replace(",", ".")))
    return pontos

def reais(v):
    return f"R$ {v:,.2f}".translate(str.maketrans(",.", ".,"))

_JS = """
export default function({ data, setStateValue }) {
  const chave = "radar_fiis_carteira";
  try {
    if (data.gravar === null) setStateValue("salva", localStorage.getItem(chave) || "");
    else localStorage.setItem(chave, data.gravar);
  } catch (e) {
    if (data.gravar === null) setStateValue("salva", "");
  }
}
"""
memoria = st.components.v2.component("memoria_carteira", js=_JS)

def ler_carteira(texto):
    """Lê 'PAPEL:cotas:preço_médio' separados por vírgula."""
    if texto == "-":
        return {}
    if texto is None:
        return {p: (0, 0.0) for p in CARTEIRA}
    posicoes = {}
    for item in filter(None, texto.split(",")):
        partes = item.split(":") + ["0", "0"]
        try:
            posicoes[partes[0]] = (int(partes[1]), float(partes[2]))
        except ValueError:
            posicoes[partes[0]] = (0, 0.0)
    return posicoes

@st.cache_data(ttl=300)
def pregao(papel):
    h = yf.Ticker(papel + ".SA").history(period="5d", interval="15m")
    h = h.dropna(subset=["Close"])
    if h.empty:
        raise ValueError("sem dados")
    h.index = h.index.tz_convert("America/Sao_Paulo").tz_localize(None)
    ultimo = h.index[-1].date()
    hoje = h[h.index.date == ultimo]
    antes = h[h.index.date < ultimo]
    anterior = float(antes["Close"].iloc[-1]) if len(antes) else float(hoje["Open"].iloc[0])
    return pd.DataFrame({"hora": hoje.index, "preço": hoje["Close"].values}), anterior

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
    if "salva" not in st.session_state:
        r = memoria(data={"gravar": None}, key="ler_memoria", on_salva_change=lambda: None)
        if getattr(r, "salva", None) is None:
            st.caption("Carregando sua carteira...")
            st.stop()
        st.session_state["salva"] = r.salva
    if st.button("🔄 Atualizar dados agora"):
        st.cache_data.clear()
        st.rerun()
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

    aba_carteira, aba_top, aba_todos = st.tabs(["💼 Minha carteira", "⭐ Melhores possibilidades", "Todos os fundos"])
    with aba_carteira:
        notas = df.set_index("Papel")["Nota"]
        if "carteira" not in st.session_state:
            salvas = ler_carteira(st.session_state["salva"] or st.query_params.get("carteira"))
            st.session_state["carteira"] = list(salvas)
            for p, (q, pm) in salvas.items():
                st.session_state[f"q_{p}"], st.session_state[f"pm_{p}"] = q, pm
        codigos = list(dados["Papel"].dropna()) + list(st.session_state["carteira"])
        opcoes = sorted({str(p) for p in codigos})
        minha = st.multiselect("Adicionar ou remover fundos", opcoes, key="carteira",
                               placeholder="Digite o código do fundo")
        resumo = st.container()
        total = custo = atual_com_custo = renda_total = 0.0
        for papel in minha:
            st.session_state.setdefault(f"q_{papel}", 0)
            st.session_state.setdefault(f"pm_{papel}", 0.0)
            linha = dados[dados["Papel"] == papel]
            if linha.empty:
                st.warning(f"{papel}: não encontrado nos dados.")
                continue
            f = linha.iloc[0]
            try:
                grafico, anterior = pregao(papel)
                preco = float(grafico["preço"].iloc[-1])
                var = (preco / anterior - 1) * 100
            except Exception:
                grafico, preco, var = None, float(f["Cotação"]), None
            pontos = analisar(f, liq)
            falhas = sum(not ok for ok, _ in pontos)
            selo = "🟢" if falhas == 0 else "🟡" if falhas == 1 else "🔴"
            hoje = "" if var is None else f" ({var:+.2f}%)"
            with st.expander(f"{selo} {papel} | {reais(preco)}{hoje}"):
                c1, c2 = st.columns(2)
                q = c1.number_input("Cotas", min_value=0, step=1, key=f"q_{papel}")
                pm = c2.number_input("Preço médio pago (R$)", min_value=0.0, step=0.01, key=f"pm_{papel}")
                valor = q * preco
                renda = valor * f["Dividend Yield"] / 100 / 12
                total += valor
                renda_total += renda
                st.write(f"Valor hoje: **{reais(valor)}** | renda estimada por mês: **{reais(renda)}**")
                if q and pm:
                    custo += q * pm
                    atual_com_custo += valor
                    st.write(f"Variação desde a compra: **{reais(valor - q * pm)}** ({(preco / pm - 1) * 100:+.2f}%), sem contar rendimentos")
                if grafico is None:
                    st.caption("Movimento do dia indisponível. Usando a cotação do Fundamentus.")
                else:
                    st.caption(f"Pregão de {grafico['hora'].iloc[-1]:%d/%m, último dado às %H:%M} (Yahoo Finance, com atraso)")
                    st.altair_chart(alt.Chart(grafico).mark_line().encode(
                        x=alt.X("hora:T", title=None),
                        y=alt.Y("preço:Q", title="R$", scale=alt.Scale(zero=False))), width="stretch")
                for ok, texto in pontos:
                    st.write(("✅ " if ok else "⚠️ ") + texto)
        with resumo:
            a, b = st.columns(2)
            a.metric("Valor da carteira", reais(total))
            b.metric("Renda estimada por mês", reais(renda_total))
            if custo:
                st.write(f"Desde a compra (fundos com preço médio): **{reais(atual_com_custo - custo)}**")
        texto = ",".join(
            f"{p}:{st.session_state[f'q_{p}']}:{st.session_state[f'pm_{p}']:.2f}" for p in minha) or "-"
        st.query_params["carteira"] = texto
        memoria(data={"gravar": texto}, key="gravar_memoria")
        st.caption("Selos e renda são estimativas. A renda usa o yield dos últimos 12 meses.")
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
