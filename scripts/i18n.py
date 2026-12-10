"""User-facing server messages, in English (the source language) and Portuguese (optional translation).

English is the key: `translate(msg, "pt")` returns the Portuguese version, or the message itself if there is no translation.
`{0}`, `{1}` mark the variable parts (names, numbers, errors from other programs), which are kept as they are."""
import re

PAIRS = [
    # server
    ("origin not allowed", "origem não permitida"),
    ("invalid token; reload the page", "token inválido; recarrega a página"),
    ("JSON expected", "esperado JSON"),
    ("empty or too large body", "corpo vazio ou grande demais"),
    ("invalid JSON", "JSON inválido"),
    ("object expected", "objeto esperado"),
    ("internal error (see the server console)", "erro interno (ver consola do servidor)"),
    ("unknown route", "rota desconhecida"),
    ("unknown project", "projeto desconhecido"),
    ("project not found", "projeto não encontrado"),
    ("document not found", "documento não encontrado"),
    ("unknown action", "ação desconhecida"),
    # features
    ("invalid id", "id inválido"),
    ("feature not found", "feature não encontrada"),
    ("missing project", "falta o projeto"),
    ("title required (max. {0} characters)", "título obrigatório (máx. {0} caracteres)"),
    ("description required (max. {0} characters)", "descrição obrigatória (máx. {0} caracteres)"),
    ("invalid model name", "nome de modelo inválido"),
    ("invalid models per phase", "modelos por fase inválidos"),
    ("unknown model: choose one from the list", "modelo desconhecido: escolhe um da lista"),
    ("this request is closed", "este pedido está fechado"),
    ("no vault configured", "nenhum vault configurado"),
    ("no vault configured: the project was added without a note", "nenhum vault configurado: o projeto foi adicionado sem nota"),
    ("unknown language", "idioma desconhecido"),
    ("unknown request type", "tipo desconhecido"),
    ("comment too long (max. {0} characters)", "comentário grande demais (máx. {0} caracteres)"),
    ("comment required (max. {0} characters)", "comentário obrigatório (máx. {0} caracteres)"),
    ("fixes can only be requested after the review", "as correções pedem-se depois da revisão"),
    ("this step has no built-in prompt", "este passo não tem um prompt incluído"),
    ("this is the demo: it deletes its sample folder when it stops, so stop it and start it again by hand", "isto é a demonstração: apaga a pasta de exemplo quando pára, por isso pára-a e arranca-a outra vez à mão"),
    ("this is the demo: nothing is changed in Claude Code's settings", "isto é a demonstração: nada é alterado nas definições do Claude Code"),
    ("that folder is not waiting for your trust", "essa pasta não está à espera da tua confiança"),
    ("the folder does not exist", "a pasta não existe"),
    ("Claude Code's config kept changing: try again", "a configuração do Claude Code continuou a mudar: tenta outra vez"),
    ("a build needs the independent review after it", "uma implementação precisa da revisão independente depois dela"),
    ("it must end with your acceptance of the review", "tem de acabar com a tua aceitação da revisão"),
    ("there is no folder for your own pipelines", "não há pasta para as tuas pipelines"),
    ("«{0}» is a built-in type: choose it as the type of request", "«{0}» é um tipo incluído: escolhe-o como tipo do pedido"),
    ("the pipeline «{0}» is not valid: {1}", "a pipeline «{0}» não é válida: {1}"),
    ("the pipeline «{0}» cannot start a request: {1}", "a pipeline «{0}» não pode iniciar um pedido: {1}"),
    ("there already is a pipeline «{0}»", "já existe uma pipeline «{0}»"),
    ("no pipeline «{0}»", "não existe a pipeline «{0}»"),
    ("«{0}» is built in: make a copy of it instead", "«{0}» é incluída: faz antes uma cópia dela"),
    ("«{0}» is built in and cannot be deleted", "«{0}» é incluída e não pode ser apagada"),
    ("id: «{0}» belongs to a built-in pipeline", "id: «{0}» pertence a uma pipeline incluída"),
    ("id: at least 3 characters", "id: pelo menos 3 caracteres"),
    ("{0} request(s) were created with «{1}»: cancel or finish them first", "{0} pedido(s) foram criados com «{1}»: cancela-os ou termina-os primeiro"),
    ("this part is waiting for the part it follows", "esta parte está à espera da parte que segue"),
    ("this type of request has no {0} phase", "este tipo de pedido não tem a fase {0}"),
    ("The plan's split has problems ({0}): ask for changes.", "A divisão do plano tem problemas ({0}): pede alterações."),
    ("The plan still has open questions (or the questions file is missing or invalid): answer them or ask for changes before it fans out.",
     "O plano ainda tem perguntas em aberto (ou o ficheiro de perguntas falta ou é inválido): responde-lhes ou pede alterações antes de o dividir."),
    ("already finished", "já terminada"),
    ("current state «{0}»; this action needs «{1}»", "estado atual «{0}»; esta ação precisa de «{1}»"),
    ("could not launch the worker: {0}", "não consegui lançar o worker: {0}"),
    ("question required (max. {0} characters)", "pergunta obrigatória (máx. {0} caracteres)"),
    ("the previous question is still being answered", "a pergunta anterior ainda está a ser respondida"),
    ("suggestion not found", "sugestão não encontrada"),
    ("the promotion plan lacks a required section (Candidate, Regression tests, Promotion steps, Post-checks, Rollback): ask for changes", "o plano da passagem não tem uma secção obrigatória (Candidate, Regression tests, Promotion steps, Post-checks, Rollback): pede alterações"),
    ("the promotion plan has no “Candidate commit: <sha>” line: ask for changes", "o plano da passagem não tem a linha «Candidate commit: <sha>»: pede alterações"),
    ("the regression verdict is NEGATIVE: the promotion cannot be approved; run the tests again or cancel", "o veredicto da regressão é NEGATIVO: a passagem não pode ser aprovada; repete os testes ou cancela"),
    ("the regression report has no readable POSITIVE or NEGATIVE verdict: run the tests again", "o relatório de regressão não tem um veredicto POSITIVE ou NEGATIVE legível: repete os testes"),
    ("the commit that was tested is not the planned candidate: run the tests again", "o commit testado não é o candidato do plano: repete os testes"),
    ("the report has no “Ready to publish” section: ask for changes so the worker writes it", "o relatório não tem a secção «Ready to publish»: pede alterações para o worker a escrever"),
    ("the report says the commit was not made: ask for changes or cancel", "o relatório diz que o commit não foi feito: pede alterações ou cancela"),
    ("the report's push command is not allowed: only “git push -u <remote name> <branch>” on a branch that is not main or master", "o comando de push do relatório não é permitido: só «git push -u <nome do remoto> <ramo>» num ramo que não seja main nem master"),
    ("this suggestion was dismissed recently", "esta sugestão foi dispensada há pouco"),
    ("the suggestions file is damaged: fix or remove it", "o ficheiro de sugestões está danificado: corrige-o ou remove-o"),
    ("this worker already has {0} open suggestions", "este worker já tem {0} sugestões em aberto"),
    ("unknown kind ({0})", "tipo desconhecido ({0})"),
    ("too many open suggestions: dismiss some on the dashboard first", "demasiadas sugestões em aberto: dispensa algumas no dashboard"),
    ("could not launch the validator: {0}", "não consegui lançar o validador: {0}"),
    # pending items
    ("text too long (max. {0} characters)", "texto grande demais (máx. {0} caracteres)"),
    ("unknown state", "estado desconhecido"),
    ("pending item not found", "pendente não encontrado"),
    ("project “{0}” does not exist (see: python scripts/chief.py projects)", "projeto «{0}» não existe (ver: python scripts/chief.py projects)"),
    # curation
    ("a curation is already running", "já há uma curadoria a correr"),
    ("the inbox is empty: no drafts to process", "a inbox está vazia: não há rascunhos para tratar"),
    # projects
    ("give the full path of the folder", "indica o caminho completo da pasta"),
    ("the path must be absolute (e.g. D:/Projects/my-repo)", "o caminho tem de ser completo (ex.: D:/Projetos/meu-repo)"),
    ("that folder does not exist (or is not a folder)", "essa pasta não existe (ou não é uma pasta)"),
    ("a drive root is not accepted", "não aceito a raiz de um disco"),
    ("sensitive folder (keys, secrets or personal documents): not adding it", "pasta sensível (chaves, segredos ou documentos pessoais): não a adiciono"),
    ("this is the Vault (or inside it): knowledge lives there, it is not a project", "é o Vault (ou fica dentro dele): o conhecimento fica lá, não é um projeto"),
    ("this is the Chief (or inside it): the Chief does not launch workers in it", "é o Chief (ou fica dentro dele): o Chief não lança workers nele"),
    ("this folder is in the ignore list (projects.json): remove it from there first if you want it", "esta pasta está na lista de ignoradas (projects.json): tira-a de lá primeiro, se a queres"),
    ("it already appears as a project", "já aparece como projeto"),
    ("it is already part of an existing project", "já faz parte de um projeto existente"),
    ("invalid URL: use https://github.com/owner/repo or git@github.com:owner/repo (no credentials or parameters)", "URL inválido: usa https://github.com/dono/repo ou git@github.com:dono/repo (sem credenciais nem parâmetros)"),
    ("I only clone from {0}", "só clono de {0}"),
    ("invalid repo name", "nome de repo inválido"),
    ("that name is in the ignore list (projects.json)", "esse nome está na lista de ignoradas (projects.json)"),
    ("the folder {0} already exists: if it is the same repo, use «Add project» with that path", "já existe a pasta {0}: se é o mesmo repo, usa «Adicionar projeto» com esse caminho"),
    ("the clone took too long and was cancelled", "o clone demorou demasiado e foi cancelado"),
    ("Docker services are disabled in the demo", "os serviços Docker estão desativados na demo"),
    ("unknown action: use up or stop", "ação desconhecida: usa up ou stop"),
    ("this project has no Docker Compose file", "este projeto não tem ficheiro Docker Compose"),
    ("Docker is not installed on this machine", "o Docker não está instalado nesta máquina"),
    ("the Docker services are already being changed ({0})", "os serviços Docker já estão a ser alterados ({0})"),
    ("could not run docker: {0}", "não consegui correr o docker: {0}"),
    ("could not start docker compose {0}: {1}", "não consegui arrancar o docker compose {0}: {1}"),
    ("Docker did not answer: {0}", "o Docker não respondeu: {0}"),
    ("Docker gave an answer the Chief cannot read", "o Docker deu uma resposta que o Chief não consegue ler"),
    ("this project's services run from another folder ({0}): start and stop them there",
     "os serviços deste projeto correm a partir de outra pasta ({0}): liga-os e desliga-os lá"),
    # «Install on this server»
    ("installing is disabled in the demo", "a instalação está desativada na demo"),
    ("the project is being installed: wait for it to end", "o projeto está a ser instalado: espera que acabe"),
    ("the project changed since the plan was shown: look at the new plan before confirming",
     "o projeto mudou desde que o plano foi mostrado: vê o plano novo antes de confirmar"),
    ("the install cannot run", "a instalação não pode correr"),
    ("the Docker services are being changed ({0}): wait for it to end", "os serviços Docker estão a ser alterados ({0}): espera que acabe"),
    ("this project is already being installed", "este projeto já está a ser instalado"),
    ("could not start the install: {0}", "não consegui arrancar a instalação: {0}"),
    ("the install entry of this project in projects.json is invalid: {0}", "a entrada de instalação deste projeto no projects.json é inválida: {0}"),
    ("the project folder is not a git repository", "a pasta do projeto não é um repositório git"),
    ("the project's checkout is not on a branch (detached HEAD): switch to the branch to install",
     "a pasta do projeto não está num ramo (HEAD destacada): muda para o ramo a instalar"),
    ("a merge is in progress in the project: finish or abort it first", "há um merge a meio no projeto: termina-o ou aborta-o primeiro"),
    ("the branch {0} has no upstream: the code is not updated, the folder is installed as it is",
     "o ramo {0} não tem upstream: o código não é atualizado, instala-se a pasta como está"),
    ("could not fetch from {0}: {1}", "não consegui fazer fetch de {0}: {1}"),
    ("could not compare {0} with {1} (was the remote branch deleted?)", "não consegui comparar {0} com {1} (o ramo remoto foi apagado?)"),
    ("{0} and {1} have diverged ({2} local and {3} new commits): integrate them by hand first; installing only ever fast-forwards",
     "{0} e {1} divergiram ({2} commits locais e {3} novos): junta-os à mão primeiro; a instalação só faz fast-forward"),
    ("the project's checkout has uncommitted changes (they are yours: commit or stash them first)",
     "a pasta do projeto tem alterações por comitar (são tuas: faz commit ou stash primeiro)"),
    ("{0} local commit(s) not pushed to {1} are installed too", "{0} commit(s) locais sem push para {1} também são instalados"),
    ("nothing to install: the code is up to date with {0} and there is no way to install it (no compose file and no install command in projects.json)",
     "nada a instalar: o código está igual a {0} e não há forma de o instalar (sem ficheiro compose nem comando de instalação no projects.json)"),
    ("nothing to install: there is no way to install this project (no compose file and no install command in projects.json)",
     "nada a instalar: não há forma de instalar este projeto (sem ficheiro compose nem comando de instalação no projects.json)"),
    ("the container {0} already exists, started from another folder ({1}): installing here would collide with it. If the project runs from there, give it an install command in projects.json",
     "o contentor {0} já existe, arrancado de outra pasta ({1}): instalar aqui chocaria com ele. Se o projeto corre a partir de lá, dá-lhe um comando de instalação no projects.json"),
    ("the container {0} already exists, started outside docker compose: installing here would collide with it. If the project runs from there, give it an install command in projects.json",
     "o contentor {0} já existe, arrancado fora do docker compose: instalar aqui chocaria com ele. Se o projeto corre a partir de lá, dá-lhe um comando de instalação no projects.json"),
    ("fast-forwarded {0} to {1} ({2} commit(s))", "{0} avançou para {1} ({2} commit(s))"),
    ("the code could not be fast-forwarded, nothing was installed: {0}", "não foi possível avançar o código, nada foi instalado: {0}"),
    ("the code is up to date; there is nothing else to install", "o código está atualizado; não há mais nada a instalar"),
    ("{0} took too long and was stopped waiting for", "{0} demorou demasiado e deixou-se de esperar por ele"),
    ("the install failed: {0}", "a instalação falhou: {0}"),
    ("could not run {0}: {1}", "não consegui correr {0}: {1}"),
    ("invalid name: use letters, numbers, dots, hyphens or underscores (max. 64), starting with a letter or number",
     "nome inválido: usa letras, números, pontos, hífenes ou sublinhados (máx. 64), a começar por letra ou número"),
    ("sensitive name (keys, secrets or personal documents): not creating it", "nome sensível (chaves, segredos ou documentos pessoais): não o crio"),
    ("the first projects folder in Settings does not exist on this machine: fix it there first",
     "a primeira pasta de projetos das Definições não existe nesta máquina: corrige-a lá primeiro"),
    ("the folder {0} already exists: use «Add project» if it is the one you want", "já existe a pasta {0}: usa «Adicionar projeto» se é essa que queres"),
    ("git init failed: {0}", "o git init falhou: {0}"),
    ("could not create the repository: {0}", "não consegui criar o repositório: {0}"),
    ("could not create the repository: {0} was created but is not listed as a project",
     "não consegui criar o repositório: {0} foi criado mas não aparece como projeto"),
    ("could not run git: {0}", "não consegui correr o git: {0}"),
    ("the clone failed (private repo without login, missing repo, or no network; for private repos log in once with “gh auth login”): {0}", "o clone falhou (repo privado sem login, inexistente ou sem rede; nos privados faz login uma vez com «gh auth login»): {0}"),
    ("invalid category: use letters, numbers, spaces or hyphens (max. 30)", "categoria inválida: usa letras, números, espaços ou hífenes (máx. 30)"),
    ("this does not look like a vault: the wiki folder or the 00-Index.md file is missing", "não parece um vault: falta a pasta wiki ou o ficheiro 00-Index.md"),
    ("that folder is already in the list", "essa pasta já está na lista"),
    ("that folder is not in the list", "essa pasta não está na lista"),
    ("at least one projects folder must remain (it is where repos are cloned)", "tem de ficar pelo menos uma pasta de projetos (é onde se clonam os repos)"),
    ("I could not tell where this project comes from", "não consegui perceber de onde vem este projeto"),
    ("this project comes from a projects folder: move the folder on disk", "este projeto vem de uma pasta de projetos: move a pasta no disco"),
    ("invalid host: {0}", "anfitrião inválido: {0}"),
    ("cannot read Claude Code settings: {0}", "não foi possível ler as definições do Claude Code: {0}"),
    ("Claude Code settings are not a JSON object", "as definições do Claude Code não são um objeto JSON"),
    ("your status line is not a command; connect it by hand (see `chief.py plan`)", "o teu status line não é um comando; liga-o à mão (vê `chief.py plan`)"),
    ("give between 1 and {0} hosts (e.g. github.com)", "indica entre 1 e {0} anfitriões (ex.: github.com)"),
    ("empty task", "tarefa vazia"),
    ("nothing to archive", "nada para arquivar"),
    ("the project folder does not exist", "a pasta do projeto não existe"),
    ("invalid session id", "id de sessão inválido"),
    ("could not open the terminal: {0}", "não consegui abrir o terminal: {0}"),
    ("claude --bg did not start: {0}", "claude --bg não arrancou: {0}"),
    # extraction into the vault
    ("extracting the project's information into the vault", "a extrair a informação do projeto para o vault"),
    ("to extract the information into the vault, open claude once in {0} and accept the folder trust: the extraction then starts by itself", "para extrair a informação para o vault, abre o claude uma vez em {0} e aceita a confiança na pasta: a extração arranca sozinha"),
    ("could not launch the extraction into the vault ({0})", "não consegui lançar a extração para o vault ({0})"),
    # requests and their projects, kinds, clean-up
    ("this project has {0} open request(s): finish or cancel them first", "este projeto tem {0} pedido(s) em aberto: conclui-os ou cancela-os primeiro"),
    ("the request this one follows was not found", "o pedido a que este dá seguimento não foi encontrado"),
    ("this kind of request cannot be converted", "este tipo de pedido não pode ser convertido"),
    ("the request already is of that kind", "o pedido já é desse tipo"),
    ("the kind can only be changed while the request waits on its first phase", "o tipo só pode ser mudado enquanto o pedido espera na primeira fase"),
    ("only a finished or cancelled request can be cleaned up", "só se pode limpar um pedido concluído ou cancelado"),
    ("only a finished request can be integrated", "só um pedido concluído pode ser integrado"),
    ("this request's project folder is not known", "não se conhece a pasta do projeto deste pedido"),
    ("the pipeline did not commit this request: there is nothing to integrate", "o pipeline não comitou este pedido: não há nada para integrar"),
    ("this request's project folder is not known: remove the worktree by hand", "não se conhece a pasta do projeto deste pedido: remove o worktree à mão"),
    ("the worktree was not removed: {0}", "o worktree não foi removido: {0}"),
    ("session not found", "sessão não encontrada"),
    ("this project is not a git repository", "este projeto não é um repositório git"),
    ("give the full remote URL (https://host/owner/repo or git@host:owner/repo)", "indica a URL completa do remote (https://host/dono/repo ou git@host:dono/repo)"),
]



def _compile(en: str):
    parts = re.split(r"\{(\d+)\}", en)
    rx = "".join(re.escape(p) if i % 2 == 0 else f"(?P<g{p}>.*)" for i, p in enumerate(parts))
    return re.compile(rx, re.S)


_EXACT = {en: pt for en, pt in PAIRS if "{" not in en}
_PATTERNS = [(_compile(en), pt) for en, pt in PAIRS if "{" in en]


def translate(msg, lang: str) -> str:
    """The message in the requested language ("en" returns it as is; so does anything without a translation)."""
    msg = str(msg)
    if lang != "pt":
        return msg
    if msg in _EXACT:
        return _EXACT[msg]
    for rx, pt in _PATTERNS:
        m = rx.fullmatch(msg)
        if m:
            return pt.format(*[m.group(f"g{i}") for i in range(len(m.groupdict()))])
    return msg


def request_lang(header) -> str:
    """Language requested by the X-Lang header: only "pt" is different; everything else is English."""
    return "pt" if str(header or "").strip().lower().startswith("pt") else "en"
