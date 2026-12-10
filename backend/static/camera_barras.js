(() => {
  const form = document.getElementById("novo-produto");
  const barras = form.elements.codigo_barras;
  const abrir = document.getElementById("abrir-camera-barras");
  const fechar = document.getElementById("fechar-camera-barras");
  const painel = document.getElementById("camera-barras");
  const visualizacao = document.getElementById("camera-barras-video");
  const status = document.getElementById("status-barras");
  let sessao;
  let biblioteca;

  function carregarLeitor() {
    if (!biblioteca) {
      biblioteca = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "https://cdn.jsdelivr.net/npm/@zxing/browser@0.2.1/umd/zxing-browser.min.js";
        script.integrity = "sha384-HRtzk9lZgkbSgvUyQrnfC/GxiXZgwaNyD7hC9wcXlsBpDhkS80ISl73juef2FRuf";
        script.crossOrigin = "anonymous";
        script.referrerPolicy = "no-referrer";
        script.onload = () => {
          const leitor = window.ZXingBrowser?.BrowserMultiFormatOneDReader;
          if (leitor) resolve(leitor);
          else reject(new Error("Biblioteca do leitor indisponível."));
        };
        script.onerror = () => reject(new Error("Falha ao carregar o leitor."));
        document.head.append(script);
      }).catch((erro) => {
        biblioteca = null;
        throw erro;
      });
    }
    return biblioteca;
  }

  function desligar(mensagem) {
    const atual = sessao;
    if (!atual) return;
    sessao = null;
    atual.media?.getTracks().forEach((trilha) => trilha.stop());
    atual.video.remove();
    painel.hidden = true;
    abrir.disabled = false;
    abrir.setAttribute("aria-expanded", "false");
    if (mensagem) status.textContent = mensagem;
    if (painel.contains(document.activeElement)) abrir.focus();
    if (atual.controle) pararLeitor(atual.controle);
  }

  function pararLeitor(controle) {
    // A biblioteca também encerra a captura quando há controle de lanterna.
    Promise.resolve().then(() => controle.stop()).catch(() => {});
  }

  async function ligar() {
    if (sessao) return;
    if (!window.isSecureContext) {
      status.textContent = "Abra o ApPdv por HTTPS para usar a câmera do celular.";
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      status.textContent = "Câmera indisponível neste navegador. Digite o código de barras.";
      return;
    }

    const video = document.createElement("video");
    video.setAttribute("playsinline", "");
    video.setAttribute("aria-label", "Imagem da câmera");
    video.muted = true;
    video.autoplay = true;
    visualizacao.append(video);
    const atual = { video };
    sessao = atual;
    abrir.disabled = true;
    abrir.setAttribute("aria-expanded", "true");
    painel.hidden = false;
    fechar.focus();
    status.textContent = "Preparando a câmera…";

    try {
      const Leitor = await carregarLeitor();
      if (sessao !== atual) return;
      const media = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 } },
      });
      if (sessao !== atual) {
        media.getTracks().forEach((trilha) => trilha.stop());
        return;
      }
      atual.media = media;
      status.textContent = "Aponte a câmera para o código de barras.";

      const controle = await new Leitor().decodeFromStream(media, video, (resultado, erro, controleLeitura) => {
        const codigo = resultado?.getText().trim();
        if (sessao !== atual || !codigo || codigo.length > barras.maxLength) return;
        atual.controle = controleLeitura;
        desligar();
        barras.value = codigo;
        barras.dispatchEvent(new Event("codigo-barras-lido"));
      });
      if (sessao === atual) atual.controle = controle;
      else if (!atual.controle) pararLeitor(controle);
    } catch (erro) {
      if (sessao !== atual) return;
      const mensagem = erro.name === "NotAllowedError"
        ? "Permita o acesso à câmera nas configurações do navegador ou digite o código."
        : "Não foi possível iniciar a leitura pela câmera. Tente novamente ou digite o código.";
      desligar(mensagem);
    }
  }

  const instrucao = "Leia o código de barras ou digite e pressione Enter.";
  abrir.addEventListener("click", ligar);
  fechar.addEventListener("click", () => desligar(instrucao));
  painel.addEventListener("keydown", (evento) => {
    if (evento.key === "Escape") desligar(instrucao);
  });
  form.addEventListener("submit", () => desligar());
  window.addEventListener("pagehide", () => desligar());
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) desligar(instrucao);
  });
})();
