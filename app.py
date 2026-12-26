import hashlib
import hmac
import io
import json
import secrets
import time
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
  const ler = (k) => { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } };
  if (!data.chave) {
    setStateValue("salva", JSON.stringify([ler("radar_fiis_carteira"), ler("radar_fiis_senha"), ler("radar_fiis_meta"), ler("radar_fiis_orcamento")]));
  } else {
    try { localStorage.setItem(data.chave, data.valor); } catch (e) {}
  }
}
"""
memoria = st.components.v2.component("memoria_carteira", js=_JS)

def guardar(chave, valor):
    memoria(data={"chave": "radar_fiis_" + chave, "valor": valor}, key="gravar_" + chave)

def criar_hash(senha, sal=None):
    sal = sal or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", senha.encode(), bytes.fromhex(sal), 200_000)
    return f"{sal}${h.hex()}"

def confere(senha, salvo):
    try:
        return hmac.compare_digest(criar_hash(senha, salvo.split("$")[0]), salvo)
    except ValueError:
        return False

def formulario_senha(nome, pedir_atual):
    with st.form(nome, clear_on_submit=True):
        atual = st.text_input("Senha atual", type="password") if pedir_atual else ""
        nova = st.text_input("Nova senha (mínimo 6 caracteres)", type="password")
        repetida = st.text_input("Repita a nova senha", type="password")
        if st.form_submit_button("Salvar senha"):
            if pedir_atual and not confere(atual, st.session_state["senha"]):
                st.error("Senha atual incorreta.")
            elif len(nova) < 6:
                st.error("Use pelo menos 6 caracteres.")
            elif nova != repetida:
                st.error("As senhas não são iguais.")
            else:
                st.session_state["senha"] = criar_hash(nova)
                st.session_state["liberado"] = True
                st.session_state.pop("apagar", None)
                st.rerun()

def trancar():
    """Mostra só a tela de senha até o acesso ser liberado."""
    if st.session_state.get("liberado"):
        return
    if st.session_state.get("apagar"):
        guardar("carteira", "")
        guardar("senha", "")
        guardar("meta", "")
        guardar("orcamento", "")
    if not st.session_state["senha"]:
        st.subheader("Crie sua senha de acesso")
        formulario_senha("criar", False)
        st.stop()
    with st.form("entrar", clear_on_submit=True):
        senha = st.text_input("Senha", type="password")
        if st.form_submit_button("Entrar"):
            if confere(senha, st.session_state["senha"]):
                st.session_state["liberado"] = True
                st.rerun()
            time.sleep(2)
            st.error("Senha incorreta.")
    with st.expander("Esqueci a senha"):
        st.write("Redefinir apaga também a carteira salva neste aparelho.")
        if st.checkbox("Quero apagar tudo") and st.button("Apagar e criar nova senha"):
            st.session_state.clear()
            st.session_state.update(salva="", senha="", meta="", orcamento="", apagar=True)
            st.query_params.clear()
            st.rerun()
    st.stop()

@st.fragment(run_every=900)
def atualizar_sozinho():
    """Recarrega a tela a cada 15 minutos enquanto o app estiver aberto."""
    if time.time() - st.session_state.get("ultima_carga", 0) >= 890:
        st.session_state["ultima_carga"] = time.time()
        st.rerun()

@st.cache_data(ttl=21600)
def rendimentos(papel):
    d = yf.Ticker(papel + ".SA").dividends
    if d.empty:
        raise ValueError("sem dados")
    d.index = d.index.tz_localize(None)
    d = d[d.index > pd.Timestamp.now() - pd.DateOffset(months=12)]
    return pd.DataFrame({"mês": d.index.strftime("%Y-%m"), "R$ por cota": d.values}).groupby("mês", as_index=False).sum()

def aporte_necessario(alvo, atual, taxa, meses):
    """Aporte mensal para chegar ao patrimônio alvo, reinvestindo os rendimentos."""
    fator = (1 + taxa) ** meses
    return max(0.0, (alvo - atual * fator) * taxa / (fator - 1))

def aba_de_historico(codigos, minha):
    papel = st.selectbox("Fundo", list(minha) + [c for c in codigos if c not in minha], key="hist")
    try:
        h = rendimentos(papel)
    except Exception:
        st.warning("Histórico indisponível para este fundo no momento.")
        return
    if h.empty:
        st.info("Nenhum rendimento nos últimos 12 meses.")
        return
    st.bar_chart(h, x="mês", y="R$ por cota")
    ultimo, media = h["R$ por cota"].iloc[-1], h["R$ por cota"].mean()
    st.write(f"Último mês com pagamento: R$ {ultimo:.2f} | média do período: R$ {media:.2f}")
    if ultimo < media * 0.9:
        st.warning("O último rendimento ficou mais de 10% abaixo da média.")
    st.caption("Fonte: Yahoo Finance. Confira no informe do fundo; amortizações podem aparecer junto.")

def aba_de_comparacao(dados, codigos, minha):
    escolha = st.multiselect("Escolha 2 ou 3 fundos", codigos, default=[p for p in minha if p in codigos][:2],
                             max_selections=3, key="comparar")
    if len(escolha) < 2:
        st.info("Selecione pelo menos dois fundos.")
        return
    cols = ["Segmento", "Cotação", "P/VP", "Dividend Yield", "Vacância Média", "Qtd de imóveis", "Liquidez"]
    t = dados.drop_duplicates("Papel").set_index("Papel").loc[escolha, cols]
    st.dataframe(t.astype(str).T, width="stretch")
    st.caption("Compare de preferência fundos do mesmo segmento.")

def aba_de_meta(total, renda, mostrar, mediana_dy):
    ano = datetime.now().year + 1
    st.subheader(f"Plano para {ano}")
    try:
        salvo = float(st.session_state.get("meta") or 0)
    except ValueError:
        salvo = 0.0
    alvo = st.number_input("Renda mensal que quero ter (R$)", min_value=0.0, value=salvo, step=50.0, key="meta_renda")
    st.session_state["meta"] = str(alvo)
    guardar("meta", str(alvo))
    padrao = renda * 12 / total * 100 if total else mediana_dy
    dy = st.slider("Rendimento anual considerado (%)", 6.0, 16.0, float(round(min(max(padrao, 6), 16), 1)), 0.1)
    meses = st.slider("Prazo em meses", 6, 120, 12)
    if not alvo:
        st.info("Informe a renda desejada para ver o plano.")
        return
    taxa = dy / 100 / 12
    patrimonio = alvo / taxa
    aporte = aporte_necessario(patrimonio, total, taxa, meses)
    def v(x):
        return reais(x) if mostrar else "R$ •••••"
    a, b = st.columns(2)
    a.metric("Patrimônio necessário", v(patrimonio))
    b.metric("Aporte por mês", v(aporte))
    st.progress(min(renda / alvo, 1.0), text=f"Renda atual estimada: {v(renda)} de {v(alvo)}")
    marcos, saldo = [], total
    for m in range(1, meses + 1):
        saldo = saldo * (1 + taxa) + aporte
        if m % 3 == 0 or m == meses:
            marcos.append({"Mês": m, "Patrimônio": v(saldo), "Renda mensal": v(saldo * taxa)})
    st.write("**Marcos para acompanhar**")
    st.dataframe(pd.DataFrame(marcos), hide_index=True, width="stretch")
    st.caption("Simulação: supõe preço e rendimento constantes e reinvestimento de tudo. Na prática eles variam.")

def aba_de_gastos(total, renda, mostrar, mediana_dy):
    st.subheader("Orçamento do mês")
    if not mostrar:
        st.info("Ative 'Mostrar valores e cotas' na aba Carteira para ver o orçamento.")
        return
    try:
        salvo = json.loads(st.session_state.get("orcamento") or "{}")
    except ValueError:
        salvo = {}
    def campo(nome, rotulo):
        return st.number_input(rotulo, min_value=0.0, step=50.0, value=float(salvo.get(nome, 0)), key="orc_" + nome)
    dados = {"salario": campo("salario", "Quanto ganho por mês (R$)")}
    nomes = {"moradia": "Moradia e contas", "comida": "Comida", "transporte": "Transporte",
             "diversao": "Diversão", "outros": "Outros gastos"}
    for nome, rotulo in nomes.items():
        dados[nome] = campo(nome, rotulo + " (R$)")
    st.session_state["orcamento"] = json.dumps(dados)
    guardar("orcamento", st.session_state["orcamento"])
    salario = dados["salario"]
    if not salario:
        st.info("Informe quanto você ganha por mês para ver o plano.")
        return
    gastos = sum(dados[n] for n in nomes)
    sobra = salario - gastos
    a, b = st.columns(2)
    a.metric("Total de gastos", reais(gastos))
    b.metric("Sobra no mês", reais(sobra))
    st.bar_chart(pd.DataFrame({"Gasto": list(nomes.values()), "R$": [dados[n] for n in nomes]}), x="Gasto", y="R$")
    if sobra <= 0:
        st.error("Os gastos estão iguais ou maiores que a renda. Ajuste o orçamento antes de investir.")
        return
    pct = st.slider("Quanto da sobra vai para investimentos (%)", 0, 100, 70, 5)
    aporte = sobra * pct / 100
    st.write(f"Investir por mês: **{reais(aporte)}** | guardar para imprevistos: **{reais(sobra - aporte)}**")
    alvo = float(st.session_state.get("meta") or 0)
    if not alvo:
        st.info("Defina sua renda desejada na aba Meta para ver em quanto tempo chega lá.")
        return
    dy = min(max(renda * 12 / total * 100 if total else mediana_dy, 6), 16)
    taxa, saldo, meses = dy / 100 / 12, total, 0
    while saldo * taxa < alvo and meses < 600:
        saldo, meses = saldo * (1 + taxa) + aporte, meses + 1
    if meses >= 600:
        st.warning("Neste ritmo a meta levaria mais de 50 anos.")
    else:
        st.success(f"Meta de {reais(alvo)} por mês em cerca de {meses // 12} anos e {meses % 12} meses.")
    precisa = aporte_necessario(alvo / taxa, total, taxa, 12)
    st.write(f"Para chegar em 12 meses seriam **{reais(precisa)}** por mês.")
    st.caption(f"Considera {dy:.1f}% ao ano, constante, com reinvestimento. É uma simulação.")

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
    st.markdown("""<style>
    .st-key-menu [role="tablist"] { flex-direction: column; align-items: stretch; gap: .5rem;
        width: 6.5rem; height: auto; overflow: visible; position: sticky; top: 4rem; align-self: flex-start; }
    .st-key-menu [role="tab"] { height: auto; padding: .6rem .2rem; justify-content: center; border-radius: .6rem; }
    .st-key-menu [role="tab"] p { white-space: pre-line; text-align: center; font-size: .8rem; }
    .st-key-menu [role="tab"] p::first-line { font-size: 1.6rem; }
    .st-key-menu [role="tab"][aria-selected="true"] { background: rgba(255,75,75,.15); }
    .st-key-menu [data-testid="stTabs"] > div { display: flex; flex-direction: row; gap: 1rem; align-items: flex-start; }
    .st-key-menu [role="tabpanel"] { flex: 1; min-width: 0; }
    .st-key-menu [data-baseweb="tab-highlight"], .st-key-menu [data-baseweb="tab-border"],
    .st-key-menu .react-aria-SelectionIndicator { display: none; }
    .st-key-menu [role="tabpanel"] [role="tablist"] { flex-direction: row; width: auto; position: static; overflow-x: auto; }
    .st-key-menu [role="tabpanel"] [data-testid="stTabs"] > div { display: block; }
    .st-key-menu [role="tabpanel"] [role="tab"] p { white-space: nowrap; }
    .st-key-menu [role="tabpanel"] [role="tab"] p::first-line { font-size: .9rem; }
    </style>""", unsafe_allow_html=True)
    st.title("Radar de FIIs")
    if "salva" not in st.session_state:
        r = memoria(data={"chave": None}, key="ler_memoria", on_salva_change=lambda: None)
        if getattr(r, "salva", None) is None:
            st.caption("Carregando...")
            st.stop()
        st.session_state["salva"], st.session_state["senha"], st.session_state["meta"], st.session_state["orcamento"] = json.loads(r.salva)
    trancar()
    st.session_state["ultima_carga"] = time.time()
    atualizar_sozinho()
    guardar("senha", st.session_state["senha"])
    with st.expander("🔒 Segurança"):
        if st.button("Bloquear agora"):
            st.session_state["liberado"] = False
            st.rerun()
        formulario_senha("trocar", True)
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

    menu = st.container(key="menu")
    aba_carteira, aba_meta, aba_hist, aba_comp, aba_gastos, aba_top, aba_todos = menu.tabs(
        ["💼  \nCarteira", "🎯  \nMeta", "📈  \nHistórico", "⚖️  \nComparar", "💰  \nGastos", "⭐  \nMelhores", "📋  \nTodos"])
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
        mostrar = st.toggle("👁 Mostrar valores e cotas", value=True, key="mostrar")
        def valor_rs(v):
            return reais(v) if mostrar else "R$ •••••"
        # mantém o que foi digitado mesmo com os campos ocultos
        for k in list(st.session_state):
            if str(k).startswith(("q_", "pm_")):
                st.session_state[k] = st.session_state[k]
        perdas, aprovados = [], []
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
                if mostrar:
                    c1, c2 = st.columns(2)
                    c1.number_input("Cotas", min_value=0, step=1, key=f"q_{papel}")
                    c2.number_input("Preço médio pago (R$)", min_value=0.0, step=0.01, key=f"pm_{papel}")
                q, pm = st.session_state[f"q_{papel}"], st.session_state[f"pm_{papel}"]
                if falhas == 0:
                    aprovados.append(papel)
                if q and pm and preco < pm:
                    perdas.append((papel, (preco / pm - 1) * 100, q * (preco - pm)))
                valor = q * preco
                renda = valor * f["Dividend Yield"] / 100 / 12
                total += valor
                renda_total += renda
                st.write(f"Valor hoje: **{valor_rs(valor)}** | renda estimada por mês: **{valor_rs(renda)}**")
                if q and pm:
                    custo += q * pm
                    atual_com_custo += valor
                    st.write(f"Variação desde a compra: **{valor_rs(valor - q * pm)}** ({(preco / pm - 1) * 100:+.2f}%), sem contar rendimentos")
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
            a.metric("Valor da carteira", valor_rs(total))
            b.metric("Renda estimada por mês", valor_rs(renda_total))
            if custo:
                st.write(f"Desde a compra (fundos com preço médio): **{valor_rs(atual_com_custo - custo)}**")
            if perdas:
                st.error("**Abaixo do preço que você pagou**\n\n" + "\n".join(
                    f"- {p}: {pct:.2f}% ({valor_rs(v)})" for p, pct, v in perdas))
            if aprovados:
                st.success("**Da carteira, passam nos critérios de compra:** " + ", ".join(aprovados))
            fora = selecionar(df)
            fora = fora[~fora["Papel"].isin(minha)].head(3)["Papel"]
            if len(fora):
                st.info("**Fora da carteira, para estudar:** " + ", ".join(fora))
        texto = ",".join(
            f"{p}:{st.session_state[f'q_{p}']}:{st.session_state[f'pm_{p}']:.2f}" for p in minha) or "-"
        guardar("carteira", texto)
        st.session_state["salva"] = texto
        st.query_params.clear()  # posições não ficam no endereço
        st.caption("Selos e renda são estimativas. A renda usa o yield dos últimos 12 meses.")
    codigos = sorted({str(p) for p in dados["Papel"].dropna()})
    with aba_meta:
        aba_de_meta(total, renda_total, mostrar, dy)
    with aba_hist:
        aba_de_historico(codigos, [p for p in minha if p in codigos])
    with aba_comp:
        aba_de_comparacao(dados, codigos, minha)
    with aba_gastos:
        aba_de_gastos(total, renda_total, mostrar, dy)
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
