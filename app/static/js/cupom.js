// Aplica e remove o cupom. O desconto mostrado é o que o servidor devolveu.
(function () {
    const box = document.getElementById("cupom-box")
    if (!box) return
    const el = id => document.getElementById(id)
    const input = el("cupom-codigo"), aplicar = el("cupom-aplicar"), remover = el("cupom-remover")

    // Usado por carrinho.js e checkout.js quando o frete muda e o total é refeito
    window.descontoCupom = () => parseFloat(box.dataset.desconto) || 0

    const moeda = v => v.toFixed(2).replace(".", ",").replace(/\B(?=(\d{3})+(?!\d))/g, ".")

    function mensagem(texto, erro) {
        el("cupom-mensagem").textContent = texto
        el("cupom-mensagem").classList.toggle("erro", erro)
    }

    function mostrar(dados) {
        const antes = window.descontoCupom()
        box.dataset.desconto = dados.desconto
        el("cupom-nome").textContent = dados.codigo
        el("cupom-valor").textContent = moeda(window.descontoCupom())
        el("cupom-form").hidden = Boolean(dados.codigo)
        el("cupom-aplicado").hidden = !dados.codigo
        input.value = ""

        const total = document.getElementById(box.dataset.total)
        const atual = parseFloat(total.textContent.replace(/[^\d,]/g, "").replace(",", ".")) || 0
        total.textContent = total.textContent.replace(/[\d.,]+/, moeda(atual + antes - window.descontoCupom()))
    }

    function enviar(url, corpo) {
        aplicar.disabled = remover.disabled = true
        fetch(url, {
            method: "POST",
            headers: {
                "Content-Type": "application/x-www-form-urlencoded",
                "X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]")?.value || "",
                "X-Requested-With": "XMLHttpRequest",
            },
            body: corpo,
        })
            .then(r => r.json())
            .then(dados => {
                if (dados.status !== "ok") return mensagem(dados.mensagem, true)
                // Na tela de pagamento o valor também está no Pix e nas parcelas
                if (box.dataset.recarregar) return location.reload()
                mostrar(dados)
                mensagem(dados.mensagem, false)
            })
            .catch(() => mensagem("Não foi possível conferir o cupom. Tente novamente.", true))
            .finally(() => { aplicar.disabled = remover.disabled = false })
    }

    aplicar.addEventListener("click", () => {
        if (!input.value.trim()) return mensagem("Digite o código do cupom.", true)
        enviar(box.dataset.urlAplicar, "codigo=" + encodeURIComponent(input.value))
    })
    remover.addEventListener("click", () => enviar(box.dataset.urlRemover, ""))
    input.addEventListener("keydown", e => {
        // Enter aplica o cupom em vez de enviar o formulário do checkout
        if (e.key === "Enter") { e.preventDefault(); aplicar.click() }
    })
})()
