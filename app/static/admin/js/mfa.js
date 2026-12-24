document.addEventListener("DOMContentLoaded", function () {
    const lista = document.getElementById("codigos")
    const copiar = document.getElementById("copiar-codigos")
    const texto = Array.from(lista.querySelectorAll("code"), c => c.textContent).join("\n")

    copiar.addEventListener("click", async function () {
        try {
            await navigator.clipboard.writeText(texto)
            copiar.textContent = "Copiado!"
        } catch (_) {
            // Sem acesso à área de transferência: seleciona para copiar à mão
            getSelection().selectAllChildren(lista)
            copiar.textContent = "Use Ctrl+C"
        }
        setTimeout(() => { copiar.textContent = "Copiar todos" }, 3000)
    })

    document.getElementById("imprimir-codigos").addEventListener("click", () => window.print())
})
