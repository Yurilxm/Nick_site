// Foto que não carrega (404, Cloudinary fora) vira a ilustração "sem foto".
// Fica no <head>: o erro pode ocorrer antes dos scripts do fim da página.
(function () {
    const semFoto = document.currentScript.dataset.semFoto

    document.addEventListener("error", function (e) {
        const img = e.target
        if (!(img instanceof HTMLImageElement) || img.dataset.semFoto) return

        if (img.classList.contains("img-hover")) {
            img.closest(".produto-card")?.classList.remove("tem-hover")
            img.remove()
            return
        }
        img.dataset.semFoto = "1"
        img.src = semFoto
    }, true)
})()
