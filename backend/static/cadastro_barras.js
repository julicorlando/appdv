(() => {
  const form = document.getElementById("novo-produto");
  const barras = form.elements.codigo_barras;
  const botao = document.getElementById("buscar-barras");
  const status = document.getElementById("status-barras");
  const editar = document.getElementById("editar-produto-existente");
  const sugestoes = new Map();
  let timer;
  let consulta;
  let ultimoCodigo = "";

  document.getElementById("acoes-barras").hidden = false;

  function invalidarConsulta() {
    clearTimeout(timer);
    consulta?.abort();
    consulta = null;
    ultimoCodigo = "";
    editar.hidden = true;
    for (const [campo, valor] of sugestoes) {
      if (campo.value === valor) campo.value = "";
    }
    sugestoes.clear();
  }

  async function buscar(repetir = false) {
    clearTimeout(timer);
    const codigo = barras.value.trim();
    if (!codigo || (!repetir && codigo === ultimoCodigo)) return;

    consulta?.abort();
    const atual = new AbortController();
    consulta = atual;
    ultimoCodigo = codigo;
    status.textContent = "Buscando produto…";

    try {
      const url = new URL(form.dataset.consultaBarras, window.location.href);
      url.searchParams.set("codigo", codigo);
      const resposta = await fetch(url, { signal: atual.signal, cache: "no-store" });
      const dados = await resposta.json();
      if (consulta !== atual || barras.value.trim() !== codigo) return;
      if (!resposta.ok) ultimoCodigo = "";

      if (dados.editar_url) {
        editar.href = dados.editar_url;
        editar.hidden = false;
      }
      let preenchidos = 0;
      for (const nome of ["nome", "codigo", "categoria"]) {
        const campo = form.elements[nome];
        const valor = dados.campos?.[nome];
        if (valor && !campo.value.trim()) {
          campo.value = valor;
          if (campo.value) {
            sugestoes.set(campo, campo.value);
            preenchidos++;
          }
        }
      }
      status.textContent = dados.mensagem || (preenchidos
        ? "Dados preenchidos. Confira as sugestões e complete o cadastro."
        : "Produto localizado. Confira os campos e complete o cadastro.");
    } catch {
      if (consulta !== atual) return;
      ultimoCodigo = "";
      status.textContent = "Não foi possível consultar o catálogo. Tente novamente ou preencha manualmente.";
    }
  }

  barras.addEventListener("input", () => {
    invalidarConsulta();
    status.textContent = "Leia o código de barras ou digite e pressione Enter.";
    if (/^(?:[0-9]{8}|[0-9]{12,14})$/.test(barras.value.trim())) {
      timer = setTimeout(buscar, 400);
    }
  });
  barras.addEventListener("keydown", (evento) => {
    if (evento.key === "Enter") {
      evento.preventDefault();
      buscar();
    }
  });
  barras.addEventListener("change", () => buscar());
  barras.addEventListener("codigo-barras-lido", () => {
    invalidarConsulta();
    buscar();
  });
  botao.addEventListener("click", () => buscar(true));
})();
