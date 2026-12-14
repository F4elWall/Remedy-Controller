// ===================================================================
//  Controle de remédios - lógica da tela
//  Organização do arquivo:
//    1. Utilidades     2. Estado e abas     3. Telas
//    4. Ações (botões) 5. Início
// ===================================================================


// ---------- 1. Utilidades ----------

const $ = (seletor) => document.querySelector(seletor);
let LIMITE_DIAS = 5;

// Fala com o servidor (app.py). Se vier erro, mostra um aviso.
async function api(url, metodo = 'GET', corpo) {
  const ehArquivo = corpo instanceof FormData;
  const resposta = await fetch('/api' + url, {
    method: metodo,
    headers: ehArquivo ? {} : { 'Content-Type': 'application/json' },
    body: ehArquivo ? corpo : corpo ? JSON.stringify(corpo) : undefined,
  });
  const dados = await resposta.json();
  if (dados.erro) {
    alert(dados.erro);
    throw new Error(dados.erro);
  }
  return dados;
}

// Protege o texto digitado antes de colocar na página
function esc(texto) {
  const trocas = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };
  return String(texto ?? '').replace(/[&<>"]/g, (c) => trocas[c]);
}

// "LOSARTANA POTÁSSICA" -> "Losartana Potássica"
function capitalizar(texto) {
  return String(texto).toLowerCase().replace(/(^|\s)\S/g, (c) => c.toUpperCase());
}

// "Losartana 50 mg"
// "50" -> "50 mg"; textos como "0,5%" ficam como foram digitados
function dosagem(mg) {
  const texto = String(mg).trim();
  return /^[\d.,/ ]+$/.test(texto) ? texto + '\u00a0mg' : texto;
}

function nomeComMg(med) {
  return esc(med.nome) + (med.mg ? ' ' + esc(dosagem(med.mg)) : '');
}

// Formas de apresentação: o que se conta e como se chama a embalagem
const UNIDADES = {
  comprimido: { rotulo: 'Comprimido ou cápsula',         plural: 'comprimidos', abrev: 'cp',    embalagem: 'caixa' },
  gota:       { rotulo: 'Gota (colírio): controle pela duração do frasco', plural: 'gotas', abrev: 'gotas', embalagem: 'frasco', prazo: true },
  ml:         { rotulo: 'Mililitro (xarope, solução)',   plural: 'mL',          abrev: 'mL',    embalagem: 'frasco' },
  jato:       { rotulo: 'Jato (spray, bombinha)',        plural: 'jatos',       abrev: 'jatos', embalagem: 'frasco' },
  unidade:    { rotulo: 'Unidade (ampola, adesivo…)',    plural: 'unidades',    abrev: 'un',    embalagem: 'caixa' },
};

function unidadeDe(med) {
  return UNIDADES[med.unidade] || UNIDADES.comprimido;
}

// "½ cp", "2 gotas", "2,5 mL"
function quantidade(n, tipo) {
  const u = UNIDADES[tipo] || UNIDADES.comprimido;
  const valor = u === UNIDADES.comprimido ? fracao(n) : String(n).replace('.', ',');
  return `${valor}\u00a0${u.abrev}`;
}


// "14,5" ou "14.5" -> 14.5 (quem digita no Brasil usa vírgula)
function numero(texto) {
  return Number(String(texto).trim().replace(',', '.'));
}

// 0.5 -> "½", 1.5 -> "1½", 0.25 -> "¼"; outros valores aparecem como número normal
function fracao(n) {
  const quartos = Math.round(n * 4);
  if (Math.abs(n * 4 - quartos) > 1e-9) return String(n);
  const inteiro = Math.floor(quartos / 4);
  const sinal = ['', '¼', '½', '¾'][quartos % 4];
  return inteiro ? `${inteiro}${sinal}` : sinal || '0';
}


// ---------- 2. Estado e abas ----------

let abaAtual = 'painel';
let pessoas = [];

const ABAS = {
  painel:    'Painel',
  estoque:   'Estoque',
  posologia: 'Posologia',
  cadastro:  'Cadastro',
};

function montarMenu() {
  $('#nav').innerHTML = Object.entries(ABAS)
    .map(([chave, titulo]) =>
      `<button id="aba-${chave}" onclick="irParaAba('${chave}')">${titulo}</button>`)
    .join('');
}

function irParaAba(chave) {
  abaAtual = chave;
  desenhar();
}

// Busca os dados e redesenha a aba atual
async function desenhar() {
  pessoas = await api('/dados');

  for (const chave in ABAS) {
    $('#aba-' + chave).className = chave === abaAtual ? 'ativa' : '';
  }

  $('#conteudo').innerHTML = await TELAS[abaAtual]();

  if (abaAtual === 'cadastro') atualizarTratamento();
  if (abaAtual === 'estoque' && pessoas.length) atualizarEstoque();
}


// ---------- 3. Telas ----------

// ----- Aba Painel (início): doses de hoje e compras próximas -----

let painelPessoa = 0; // 0 = todas

function escolherPessoaPainel(id) {
  painelPessoa = id;
  desenhar();
}

function botaoPessoaPainel(pessoa) {
  const ativa = pessoa.id === painelPessoa ? 'ativa' : '';
  return `<button class="pilula ${ativa}" onclick="escolherPessoaPainel(${pessoa.id})">${esc(pessoa.nome)}</button>`;
}

async function telaPainel() {
  if (!pessoas.length) return '<p>Nenhuma pessoa cadastrada. Comece pela aba Cadastro.</p>';
  const doses = await api('/doses');
  const visiveis = pessoas.filter((p) => !painelPessoa || p.id === painelPessoa);
  return `
    <div class="pilulas">${[{ id: 0, nome: 'Todos' }, ...pessoas].map(botaoPessoaPainel).join('')}</div>
    <h2>Doses de hoje</h2>
    ${visiveis.map((p) => blocoDosesHoje(p, doses)).join('')}
    <h2>Tratamentos com prazo</h2>
    ${listaTratamentos(visiveis)}
    <h2>Para comprar nos próximos ${LIMITE_DIAS} dias</h2>
    ${listaCompras(visiveis)}`;
}

// ----- Doses de hoje, por pessoa e período -----

function blocoDosesHoje(pessoa, doses) {
  const hoje = dataIso(new Date());
  const registro = Object.fromEntries(doses.map((d) => [`${d.med_id}|${d.quando}`, d]));

  const itens = pessoa.meds.filter((m) => m.ativo).flatMap((med) =>
    (med.horarios || '').split(',').map((h) => h.trim()).filter(Boolean)
      .map((hora) => ({ hora, med, dose: registro[`${med.id}|${hoje}T${hora}`] })));

  if (!itens.length) {
    return `<h3 class="sub">${esc(pessoa.nome)}</h3><p class="suave">Nenhuma dose programada (defina a posologia na aba Posologia).</p>`;
  }

  const cartoes = PERIODOS.map((periodo) => {
    const lista = itens
      .filter((i) => periodoDoHorario(i.hora) === periodo.chave)
      .sort((a, b) => a.hora.localeCompare(b.hora) || a.med.nome.localeCompare(b.med.nome));
    return `
      <div class="agenda-card ${periodo.chave}">
        <h3>${periodo.icone} ${periodo.nome}</h3>
        ${lista.length ? `<ul>${lista.map(linhaDoseHoje).join('')}</ul>` : '<p class="suave">Nada neste período.</p>'}
      </div>`;
  }).join('');

  return `<h3 class="sub">${esc(pessoa.nome)}</h3><div class="agenda">${cartoes}</div>`;
}

// ✓ tomada (o app assume que sim) · ✗ não tomada · ⏳ ainda não chegou a hora
function linhaDoseHoje({ hora, med, dose }) {
  const esquecida = dose && dose.status === 'esquecida';
  let estado = '<span class="estado">⏳</span>';
  if (dose && !esquecida) {
    estado = `<span class="estado ok">✓</span><button class="mini" onclick="alternarDose(${dose.id})">Não tomei</button>`;
  } else if (esquecida) {
    estado = `<span class="estado nao">✗</span><button class="mini" onclick="alternarDose(${dose.id})">Desfazer</button>`;
  }
  const foto = med.foto ? `<img src="${med.foto}" alt="">` : '<span class="foto-mini">💊</span>';
  return `
    <li class="${esquecida ? 'riscado' : ''}">
      <span class="hora">${hora}</span>
      ${foto}
      <span>${nomeComMg(med)} <small class="suave">${quantidade(med.dose, med.unidade)}</small></span>
      <span class="estado-box">${estado}</span>
    </li>`;
}

// ----- Tratamentos com prazo (não contínuos) -----

const dataBr = (d) => `${String(d.getDate()).padStart(2, '0')}/${String(d.getMonth() + 1).padStart(2, '0')}/${d.getFullYear()}`;

// Último dia do tratamento (início + duração - 1)
function ultimoDiaTratamento(med) {
  const d = new Date(med.inicio.slice(0, 10) + 'T00:00');
  d.setDate(d.getDate() + med.duracao_dias - 1);
  return d;
}

function tratamentoEncerrado(med) {
  const fim = new Date(med.inicio.slice(0, 10) + 'T00:00');
  fim.setDate(fim.getDate() + med.duracao_dias);
  return new Date() >= fim;
}

function listaTratamentos(pessoasVisiveis) {
  // ativos com prazo + os que já terminaram pelo prazo (para dar para corrigir uma duração errada)
  const itens = pessoasVisiveis
    .flatMap((p) => p.meds
      .filter((m) => m.duracao_dias && (m.ativo || tratamentoEncerrado(m)))
      .map((med) => ({ med, pessoa: p.nome })))
    .sort((a, b) => ultimoDiaTratamento(a.med) - ultimoDiaTratamento(b.med));

  if (!itens.length) return '<p class="suave">Nenhum tratamento com prazo no momento.</p>';
  return `<div class="compras">${itens.map(linhaTratamento).join('')}</div>`;
}

function linhaTratamento({ med, pessoa }) {
  const foto = med.foto ? `<img src="${med.foto}" alt="">` : '<span class="foto-mini">💊</span>';
  const encerrado = tratamentoEncerrado(med);
  const hoje = new Date(new Date().toDateString());
  const faltam = Math.round((ultimoDiaTratamento(med) - hoje) / 86400000); // 0 = último dia é hoje
  const quando = encerrado ? `Encerrado em ${dataBr(ultimoDiaTratamento(med))}`
    : faltam < 1 ? `Acaba hoje (${dataEmDias(0)})`
    : `Acaba em ${diasTexto(faltam)} (${dataEmDias(faltam)})`;
  return `
    <div class="compra ${!encerrado && faltam <= 1 ? 'urgente' : ''}" ${encerrado ? 'style="opacity:.6"' : ''}>
      ${foto}
      <div style="flex:1">
        <div class="nome">${nomeComMg(med)}</div>
        <div class="suave">${esc(pessoa)} · ${med.duracao_dias} dia(s) no total · ${quando}</div>
      </div>
      <button class="mini" onclick="abrirDuracao(${med.id})">Ajustar</button>
    </div>`;
}

// ----- Compras dentro do limite configurado -----

// Tratamento com prazo: o estoque não cobre o que ainda falta tomar? (compara em doses, não em dias arredondados)
function estoqueNaoChegaAoFim(med) {
  if (med.dias_trat == null) return true;
  if (med.precisa_ate_fim != null) return med.estoque < med.precisa_ate_fim - 1e-9;
  return med.dias_estoque < med.dias_trat;
}

function precisaComprarNoLimite(med) {
  if (!med.ativo) return false;
  if (med.acabando) return true;
  if (med.dias_estoque == null || med.dias_estoque > LIMITE_DIAS) return false;
  return estoqueNaoChegaAoFim(med); // tratamento curto: só se não chegar até o fim
}

function dataEmDias(dias) {
  const d = new Date();
  d.setDate(d.getDate() + Math.floor(dias));
  return `${String(d.getDate()).padStart(2, '0')}/${String(d.getMonth() + 1).padStart(2, '0')}`;
}

function listaCompras(pessoasVisiveis) {
  const itens = pessoasVisiveis
    .flatMap((p) => p.meds.filter(precisaComprarNoLimite).map((med) => ({ med, pessoa: p.nome })))
    .sort((a, b) => (a.med.acabando ? -1 : a.med.dias_estoque) - (b.med.acabando ? -1 : b.med.dias_estoque));

  if (!itens.length) return `<p class="suave">Nada precisa ser comprado nos próximos ${LIMITE_DIAS} dias. 🎉</p>`;
  return `<div class="compras">${itens.map(linhaCompra).join('')}</div>`;
}

function linhaCompra({ med, pessoa }) {
  const foto = med.foto ? `<img src="${med.foto}" alt="">` : '<span class="foto-mini">💊</span>';
  const quando = med.acabando ? 'Marcado como acabando'
    : med.dias_estoque < 1 ? 'Acaba hoje'
    : `Acaba em ${diasTexto(med.dias_estoque)} (${dataEmDias(med.dias_estoque)})`;
  const urgente = med.acabando || med.dias_estoque <= 2;
  return `
    <div class="compra ${urgente ? 'urgente' : ''}">
      ${foto}
      <div><div class="nome">${nomeComMg(med)}</div><div class="suave">${esc(pessoa)} · ${quando}</div></div>
    </div>`;
}

// ----- Aba Estoque -----

// Filtros da aba (ficam guardados enquanto você usa o app)
let estoquePessoa = 0;         // 0 = todas, ou o id da pessoa
let estoqueStatus = 'todos';   // todos | comprar | atencao | configurar
let estoqueBusca = '';
let estoqueOrdem = 'urgencia'; // urgencia | nome
let estoqueInativos = false;   // mostrar descadastrados?

const ESTADOS = [
  { chave: 'todos',      rotulo: 'Todos' },
  { chave: 'comprar',    rotulo: 'Comprar' },
  { chave: 'atencao',    rotulo: 'Atenção' },
  { chave: 'configurar', rotulo: 'Falta configurar' },
];

function semAcento(texto) {
  return String(texto).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
}

// "1 dia", "14 dias", "menos de 1 dia" (arredonda para baixo, para não enganar)
function diasTexto(dias) {
  if (dias < 1) return 'menos de 1 dia';
  const n = Math.floor(dias);
  return n === 1 ? '1 dia' : `${n} dias`;
}

function estoqueEmAtencao(med) {
  if (med.dias_estoque == null || med.dias_estoque > LIMITE_DIAS * 2) return false;
  return estoqueNaoChegaAoFim(med);
}

// Em que situação está o remédio
function estadoDoMed(med) {
  if (!med.ativo) return 'inativo';
  if (med.comprar) return 'comprar';
  const porPrazo = unidadeDe(med).prazo;
  if (porPrazo ? !med.frasco_desde : !med.tem_posologia) return 'configurar';
  if (estoqueEmAtencao(med)) return 'atencao';
  return 'ok';
}

// Os que precisam comprar vêm primeiro, depois os que acabam antes
function ordenarEstoque(meds) {
  const urgencia = (m) => !m.ativo ? 2e9 : m.comprar ? -1e6 + (m.dias_estoque ?? 0) : (m.dias_estoque ?? 1e9);
  return [...meds].sort((a, b) => estoqueOrdem === 'nome'
    ? a.nome.localeCompare(b.nome)
    : urgencia(a) - urgencia(b) || a.nome.localeCompare(b.nome));
}

function telaEstoque() {
  if (!pessoas.length) {
    return '<p>Nenhuma pessoa cadastrada. Comece pela aba Cadastro.</p>';
  }
  return `
    <div class="filtros-estoque">
      <div id="pilulas-pessoa" class="pilulas"></div>
      <div id="pilulas-status" class="pilulas pequenas"></div>
      <div class="filtros">
        <input id="busca-estoque" type="search" placeholder="Buscar remédio…" value="${esc(estoqueBusca)}"
               oninput="buscarNoEstoque(this.value)">
        <select onchange="ordenarEstoquePor(this.value)">
          <option value="urgencia" ${estoqueOrdem === 'urgencia' ? 'selected' : ''}>Mais urgentes primeiro</option>
          <option value="nome" ${estoqueOrdem === 'nome' ? 'selected' : ''}>Nome (A–Z)</option>
        </select>
        <label class="check">
          <input type="checkbox" ${estoqueInativos ? 'checked' : ''} onchange="mostrarDescadastrados(this.checked)">
          Mostrar descadastrados
        </label>
      </div>
    </div>
    <div id="lista-estoque"></div>`;
}

// Redesenha só botões de filtro e lista (assim a caixa de busca não perde o cursor)
function atualizarEstoque() {
  const base = pessoas
    .flatMap((p) => p.meds.map((m) => ({ ...m, pessoaId: p.id })))
    .filter((m) => (!estoquePessoa || m.pessoaId === estoquePessoa)
      && (estoqueInativos || m.ativo)
      && semAcento(m.nome).includes(semAcento(estoqueBusca)));

  const contagem = { todos: base.length, comprar: 0, atencao: 0, configurar: 0 };
  base.forEach((m) => { const e = estadoDoMed(m); if (e in contagem) contagem[e]++; });

  $('#pilulas-pessoa').innerHTML = [{ id: 0, nome: 'Todos' }, ...pessoas].map((p) =>
    `<button class="pilula ${estoquePessoa === p.id ? 'ativa' : ''}" onclick="filtrarEstoquePessoa(${p.id})">${esc(p.nome)}</button>`).join('');

  $('#pilulas-status').innerHTML = ESTADOS.map((e) => {
    const alerta = e.chave === 'comprar' && contagem.comprar && estoqueStatus !== 'comprar' ? 'alerta' : '';
    return `<button class="pilula ${estoqueStatus === e.chave ? 'ativa' : ''} ${alerta}" onclick="filtrarEstoqueStatus('${e.chave}')">
      ${e.rotulo} <span class="n">${contagem[e.chave]}</span></button>`;
  }).join('');

  const lista = base.filter((m) => estoqueStatus === 'todos' || estadoDoMed(m) === estoqueStatus);
  const grupos = pessoas
    .map((p) => ({ pessoa: p, meds: ordenarEstoque(lista.filter((m) => m.pessoaId === p.id)) }))
    .filter((g) => g.meds.length);

  $('#lista-estoque').innerHTML = grupos.length
    ? grupos.map((g) => `
        <h2>${esc(g.pessoa.nome)} <span class="suave">${g.meds.length}</span></h2>
        <div class="grade">${g.meds.map(cardRemedio).join('')}</div>`).join('')
    : '<p class="suave">Nenhum remédio com esses filtros.</p>';
}

function filtrarEstoquePessoa(id)  { estoquePessoa = id; atualizarEstoque(); }
function filtrarEstoqueStatus(chave) { estoqueStatus = chave; atualizarEstoque(); }
function buscarNoEstoque(texto)    { estoqueBusca = texto; atualizarEstoque(); }
function ordenarEstoquePor(ordem)  { estoqueOrdem = ordem; atualizarEstoque(); }
function mostrarDescadastrados(on) { estoqueInativos = on; atualizarEstoque(); }

// Cartão de um remédio: foto grande em cima, dados e ações embaixo
function cardRemedio(med) {
  const estado = estadoDoMed(med);
  const selos = {
    comprar:    ['Comprar', 'selo-vermelho'],
    atencao:    ['Atenção', 'selo-amarelo'],
    configurar: ['Falta configurar', 'selo-cinza'],
    inativo:    ['Descadastrado', 'selo-cinza'],
  };
  const selo = selos[estado] ? `<span class="selo ${selos[estado][1]}">${selos[estado][0]}</span>` : '';

  const foto = med.foto
    ? `<img src="${med.foto}" alt="Foto de ${esc(med.nome)}">`
    : '<span class="foto-vazia">💊<small>+ foto</small></span>';

  // Colírio (gotas) não é contado: vale a duração do frasco
  const porPrazo = unidadeDe(med).prazo;
  const tratamento = med.dias_trat != null ? `Tratamento: faltam ${med.dias_trat} dias` : 'Uso contínuo';
  const contagem = porPrazo ? '' : `<b>${quantidade(med.estoque, med.unidade)}</b> · `;

  const estoqueHtml = porPrazo ? blocoFrasco(med)
    : med.tem_posologia ? blocoDiasDeEstoque(med)
    : '<p class="suave">Defina a posologia (aba Posologia) para calcular os dias.</p>';

  const botoes = porPrazo
    ? `<button class="btn principal" onclick="novoFrasco(${med.id}, ${med.dias_frasco || 15})">Novo frasco</button>
       <button class="btn" onclick="alternarAcabando(${med.id}, ${med.acabando ? 0 : 1})">${med.acabando ? 'Desmarcar' : 'Acabando'}</button>`
    : `<button class="btn principal" onclick="adicionarCaixa(${med.id}, ${med.comp_por_caixa || "''"}, '${med.unidade}')">+ ${capitalizar(unidadeDe(med).embalagem)}</button>
       <button class="btn" title="Definir quantos você tem agora" onclick="definirEstoque(${med.id}, ${med.estoque}, '${med.unidade}')">Ajustar</button>`;

  return `
    <div class="card remedio ${med.ativo ? '' : 'encerrado'}">
      <button class="foto" title="Trocar foto" onclick="abrirFoto(${med.id})">${foto}${selo}</button>
      <div class="corpo">
        <div class="nome">${nomeComMg(med)}</div>
        <div class="suave">${contagem}${tratamento}</div>
        ${estoqueHtml}
        <div class="acoes-card">
          ${botoes}
          <details class="menu">
            <summary aria-label="Mais ações">⋯</summary>
            <div class="menu-lista">
              <button onclick="alternarAtivo(${med.id}, ${med.ativo ? 0 : 1})">${med.ativo ? 'Descadastrar' : 'Reativar'}</button>
              <button class="perigo" onclick="excluirRemedio(${med.id})">Excluir</button>
            </div>
          </details>
        </div>
      </div>
    </div>`;
}

function blocoDiasDeEstoque(med) {
  // A barra compara os dias de estoque com o que falta de tratamento (ou 14 dias no uso contínuo)
  const referencia = med.dias_trat != null ? Math.max(med.dias_trat, 1) : 14;
  const largura = Math.min(100, (med.dias_estoque || 0) / referencia * 100);
  const classe = med.comprar ? 'critico' : estoqueEmAtencao(med) ? 'atencao' : '';
  return `
    <div class="barra ${classe}"><i style="width:${largura}%"></i></div>
    <div class="dias">${diasTexto(med.dias_estoque)} de estoque</div>`;
}

// Colírio: quanto falta para o frasco acabar, pela data em que foi aberto
function blocoFrasco(med) {
  if (!med.frasco_desde) {
    return '<p class="suave">Clique em "Novo frasco" quando abrir ou comprar um, e diga quantos dias ele costuma durar.</p>';
  }
  const largura = Math.min(100, med.dias_estoque / med.dias_frasco * 100);
  const classe = med.comprar ? 'critico' : estoqueEmAtencao(med) ? 'atencao' : '';
  const texto = med.acabando ? 'Marcado como acabando' : `Dura mais ~${diasTexto(med.dias_estoque)}`;
  return `
    <div class="barra ${classe}"><i style="width:${largura}%"></i></div>
    <div class="dias">${texto}</div>`;
}

// ----- Aba Posologia -----

let pessoaFiltro = null; // pessoa escolhida na aba Posologia

function escolherPessoa(id) {
  pessoaFiltro = id;
  filtroRemedio = '';
  desenhar();
}

function botaoPessoa(pessoa) {
  const ativa = pessoa.id === pessoaFiltro ? 'ativa' : '';
  return `<button class="pilula ${ativa}" onclick="escolherPessoa(${pessoa.id})">${esc(pessoa.nome)}</button>`;
}

// Cartão de um período do dia (manhã, tarde ou noite) com a lista do que se toma nele
function cartaoPeriodo(periodo, meds) {
  const itens = meds
    .flatMap((med) => (med.horarios || '').split(',')
      .map((h) => h.trim()).filter(Boolean)
      .map((hora) => ({ hora, med })))
    .filter((item) => periodoDoHorario(item.hora) === periodo.chave)
    .sort((a, b) => a.hora.localeCompare(b.hora) || a.med.nome.localeCompare(b.med.nome));

  const lista = itens.length
    ? `<ul>${itens.map((i) => `
        <li>
          <span class="hora">${i.hora}</span>
          <span>${nomeComMg(i.med)}</span>
          <span class="dose">${quantidade(i.med.dose, i.med.unidade)}</span>
        </li>`).join('')}</ul>`
    : '<p class="suave">Nada neste período.</p>';

  return `<div class="agenda-card ${periodo.chave}"><h3>${periodo.icone} ${periodo.nome}</h3>${lista}</div>`;
}

// ----- Doses recentes, com filtros -----

let dosesCache = [];     // doses da pessoa escolhida (últimos 3 dias)
let filtroDia = '';      // '' = todos os dias, ou "2026-11-29"
let filtroRemedio = '';  // '' = todos, ou o id do remédio
let soEsquecidas = false;

function dataIso(d) {
  const dois = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${dois(d.getMonth() + 1)}-${dois(d.getDate())}`;
}

// Hoje, ontem e anteontem
function diasRecentes() {
  return [0, 1, 2].map((atras) => {
    const d = new Date();
    d.setDate(d.getDate() - atras);
    const rotulo = atras === 0 ? 'Hoje' : atras === 1 ? 'Ontem' : `${String(d.getDate()).padStart(2, '0')}/${String(d.getMonth() + 1).padStart(2, '0')}`;
    return { iso: dataIso(d), rotulo };
  });
}

function blocoDoses() {
  const remedios = [...new Map(dosesCache.map((d) => [String(d.med_id), nomeComMg({ nome: d.med, mg: d.mg })]))];
  const doses = dosesCache.filter((d) =>
    (!filtroDia || d.quando.slice(0, 10) === filtroDia) &&
    (!filtroRemedio || String(d.med_id) === filtroRemedio) &&
    (!soEsquecidas || d.status === 'esquecida'));

  const botoesDia = [{ iso: '', rotulo: 'Todos os dias' }, ...diasRecentes()].map((d) =>
    `<button class="pilula ${filtroDia === d.iso ? 'ativa' : ''}" onclick="filtrarDia('${d.iso}')">${d.rotulo}</button>`).join('');

  const opcoes = remedios.map(([id, nome]) =>
    `<option value="${id}" ${filtroRemedio === id ? 'selected' : ''}>${nome}</option>`).join('');

  const tabela = doses.length ? `
    <table>
      <tr><th>Quando</th><th>Remédio</th><th>Qtd</th><th></th></tr>
      ${doses.map(linhaDose).join('')}
    </table>`
    : `<p class="suave">${dosesCache.length ? 'Nenhuma dose com esses filtros.' : 'Nenhuma dose registrada ainda.'}</p>`;

  return `
    <h2>Doses dos últimos 3 dias</h2>
    <p class="suave">Marque "Dose esquecida" para devolver ao estoque o que não foi tomado.</p>
    <div class="filtros">
      <div class="pilulas pequenas">${botoesDia}</div>
      <select onchange="filtrarRemedio(this.value)">
        <option value="">Todos os remédios</option>${opcoes}
      </select>
      <label class="check">
        <input type="checkbox" ${soEsquecidas ? 'checked' : ''} onchange="filtrarEsquecidas(this.checked)"> Só esquecidas
      </label>
    </div>
    ${tabela}`;
}

// Os filtros redesenham só esta parte, para não apagar o que você digitou na posologia
function atualizarDoses() { $('#bloco-doses').innerHTML = blocoDoses(); }
function filtrarDia(iso)       { filtroDia = iso; atualizarDoses(); }
function filtrarRemedio(id)    { filtroRemedio = id; atualizarDoses(); }
function filtrarEsquecidas(on) { soEsquecidas = on; atualizarDoses(); }

async function telaPosologia() {
  if (!pessoas.length) return '<p>Nenhuma pessoa cadastrada. Comece pela aba Cadastro.</p>';
  if (!pessoas.some((p) => p.id === pessoaFiltro)) pessoaFiltro = pessoas[0].id;

  const pessoa = pessoas.find((p) => p.id === pessoaFiltro);
  const ativos = pessoa.meds.filter((m) => m.ativo);
  const semPosologia = ativos.filter((m) => !m.tem_posologia);
  dosesCache = (await api('/doses')).filter((d) => d.pessoa_id === pessoa.id);
  if (!dosesCache.some((d) => String(d.med_id) === filtroRemedio)) filtroRemedio = '';

  return `
    <div class="pilulas">${pessoas.map(botaoPessoa).join('')}</div>

    <h2>O que ${esc(pessoa.nome)} toma</h2>
    <div class="agenda">${PERIODOS.map((p) => cartaoPeriodo(p, ativos)).join('')}</div>
    ${semPosologia.length
      ? `<p class="aviso">⚠️ Sem posologia definida: ${semPosologia.map((m) => nomeComMg(m)).join(', ')}. Preencha abaixo.</p>`
      : ''}

    <h2>Ajustar posologia</h2>
    <p class="suave">Quantos comprimidos por vez e em quais períodos do dia. Meio comprimido: 0,5. Colírio com uma gota em cada olho: 2. A mudança vale a partir de agora.</p>
    ${ativos.length ? `
      <table>
        <tr><th>Remédio</th><th>Dose por vez</th><th>Períodos e horários</th><th></th></tr>
        ${ativos.map(linhaPosologia).join('')}
      </table>` : '<p class="suave">Nenhum remédio ativo para esta pessoa.</p>'}

    <div id="bloco-doses">${blocoDoses()}</div>`;
}

// Períodos do dia: cada um tem um horário padrão e uma faixa permitida
const PERIODOS = [
  { chave: 'manha', icone: '🌅', nome: 'Manhã', padrao: '08:00', min: '00:00', max: '11:59' },
  { chave: 'tarde', icone: '☀️', nome: 'Tarde', padrao: '14:00', min: '12:00', max: '17:59' },
  { chave: 'noite', icone: '🌙', nome: 'Noite', padrao: '20:00', min: '18:00', max: '23:59' },
];

// "14:30" -> 'tarde'
function periodoDoHorario(hhmm) {
  const hora = Number(hhmm.split(':')[0]);
  return hora < 12 ? 'manha' : hora < 18 ? 'tarde' : 'noite';
}

// Lê os horários salvos ("08:00,20:00") e separa por período: { manha: '08:00', noite: '20:00' }
function horariosPorPeriodo(med) {
  const porPeriodo = {};
  for (const h of (med.horarios || '').split(',').map((x) => x.trim()).filter(Boolean)) {
    const chave = periodoDoHorario(h);
    if (!porPeriodo[chave]) porPeriodo[chave] = h;
  }
  return porPeriodo;
}

// Checkbox + horário para manhã, tarde e noite
function camposPeriodos(med) {
  const salvos = horariosPorPeriodo(med);
  const campos = PERIODOS.map((p) => {
    const marcado = p.chave in salvos;
    return `
      <label class="periodo">
        <input type="checkbox" id="marca-${med.id}-${p.chave}" ${marcado ? 'checked' : ''}
               onchange="atualizarPeriodo(${med.id}, '${p.chave}')">
        ${p.nome}
        <input type="time" id="hora-${med.id}-${p.chave}" value="${salvos[p.chave] || p.padrao}"
               min="${p.min}" max="${p.max}" ${marcado ? '' : 'disabled'}>
      </label>`;
  });
  return `<div class="periodos">${campos.join('')}</div>`;
}

// Só deixa editar o horário dos períodos que estão marcados
function atualizarPeriodo(id, chave) {
  $(`#hora-${id}-${chave}`).disabled = !$(`#marca-${id}-${chave}`).checked;
}

function linhaPosologia(med) {
  return `
    <tr>
      <td>${nomeComMg(med)}</td>
      <td><div class="campo-dose"><input id="dose-${med.id}" type="number" min="0.25" step="0.25" value="${med.dose}"><span class="suave">${unidadeDe(med).plural}</span></div></td>
      <td>${camposPeriodos(med)}</td>
      <td><button class="btn principal" onclick="salvarPosologia(${med.id})">Salvar</button></td>
    </tr>`;
}

function linhaDose(dose) {
  const esquecida = dose.status === 'esquecida';
  return `
    <tr class="${esquecida ? 'esquecida' : ''}">
      <td>${dose.quando.replace('T', ' ')}</td>
      <td>${nomeComMg({ nome: dose.med, mg: dose.mg })}</td>
      <td>${dose.qtd}</td>
      <td><button class="btn" onclick="alternarDose(${dose.id})">${esquecida ? 'Desfazer' : 'Dose esquecida'}</button></td>
    </tr>`;
}

// ----- Aba Cadastro -----

function telaCadastro() {
  const listaPessoas = pessoas.map((p) =>
    `${esc(p.nome)} <a href="#" onclick="excluirPessoa(${p.id}, '${esc(p.nome)}'); return false">(excluir)</a>`
  ).join(' · ');

  const opcoesPessoa = pessoas.map((p) => `<option value="${p.id}">${esc(p.nome)}</option>`).join('');
  const opcoesDias = [3, 5, 7, 14, 30].map((n) => `<option>${n}</option>`).join('');

  return `
    <h2>Nova pessoa</h2>
    <form onsubmit="cadastrarPessoa(event)">
      <label>Nome<input name="nome" required></label>
      <button class="btn principal">Adicionar pessoa</button>
    </form>
    <p class="suave">${listaPessoas}</p>

    <h2>Novo remédio</h2>
    <form onsubmit="cadastrarRemedio(event)">
      <label>Pessoa
        <select name="pessoa_id" required>${opcoesPessoa}</select>
      </label>
      <label>Remédio
        <input name="nome" id="campo-nome" autocomplete="off" required
               placeholder="Comece a digitar (ex: losartana)"
               oninput="buscarRemedio(this.value)">
      </label>
      <label>Dosagem
        <input name="mg" placeholder="ex: 50 (mg) ou 0,5%">
      </label>
      <label>Forma
        <select name="unidade">
          ${Object.entries(UNIDADES).map(([chave, u]) => `<option value="${chave}">${u.rotulo}</option>`).join('')}
        </select>
      </label>
      <label>Tratamento
        <select name="trat" id="campo-trat" onchange="atualizarTratamento()">
          <option value="">Contínuo</option>
          ${opcoesDias}
          <option value="outro">Outro período</option>
        </select>
      </label>
      <label id="bloco-data" class="oculto">Até o dia
        <input type="date" name="ate" id="campo-ate" oninput="atualizarTratamento()">
      </label>

      <div id="sugestoes"></div>
      <div id="resumo-tratamento" class="suave" style="grid-column: 1 / -1"></div>
      <button class="btn principal">Cadastrar remédio</button>
    </form>
    <p class="suave">Depois de cadastrar, defina a posologia na aba Posologia e a quantidade na aba Estoque.</p>`;
}

// Quantos dias vão de hoje até a data escolhida (contando os dois dias)
function diasAteData(dataIso) {
  const hoje = new Date(new Date().toDateString());
  const fim = new Date(dataIso + 'T00:00');
  return Math.round((fim - hoje) / 86400000) + 1;
}

// Mostra a frase "Serão N dias..." conforme a opção de tratamento
function atualizarTratamento() {
  const escolha = $('#campo-trat').value;
  const data = $('#campo-ate').value;
  let frase;

  $('#bloco-data').className = escolha === 'outro' ? '' : 'oculto';

  if (escolha === '') {
    frase = 'Uso contínuo, sem data para acabar.';
  } else if (escolha !== 'outro') {
    frase = `Tratamento de ${escolha} dias a partir de hoje.`;
  } else if (!data) {
    frase = 'Escolha a data final.';
  } else {
    const dias = diasAteData(data);
    const dataBr = data.split('-').reverse().join('/');
    frase = dias > 0
      ? `Serão ${dias} dia(s), de hoje até ${dataBr}.`
      : 'Escolha uma data de hoje em diante.';
  }
  $('#resumo-tratamento').textContent = frase;
}

// Busca de nomes no catálogo da Anvisa (espera 250 ms depois de parar de digitar)
let temporizadorBusca;

function buscarRemedio(texto) {
  clearTimeout(temporizadorBusca);
  temporizadorBusca = setTimeout(async () => {
    const resultado = await api('/buscar?q=' + encodeURIComponent(texto));
    $('#sugestoes').innerHTML = resultado.itens.length
      ? resultado.itens.map(botaoSugestao).join('')
      : avisoCatalogoVazio(resultado.catalogo, texto);
  }, 250);
}

function botaoSugestao(item) {
  const ehGenerico = !item.principio || item.principio.toLowerCase() === item.nome.toLowerCase();
  const detalhe = ehGenerico ? 'genérico' : capitalizar(item.principio);
  return `<button type="button" class="btn sugestao" data-nome="${esc(item.nome)}"
            onclick="escolherRemedio(this.dataset.nome)">
            ${esc(capitalizar(item.nome))} <span class="suave">${esc(detalhe)}</span>
          </button>`;
}

function avisoCatalogoVazio(tamanhoCatalogo, texto) {
  if (tamanhoCatalogo || texto.length < 2) return '';
  return `<span class="suave">Lista de nomes ainda não carregada.
    <a href="#" onclick="baixarCatalogo(); return false">Baixar da Anvisa</a>
    (ou digite o nome à mão).</span>`;
}

function escolherRemedio(nome) {
  const busca = encodeURIComponent(nome + ' caixa remédio');
  $('#campo-nome').value = capitalizar(nome);
  $('#sugestoes').innerHTML =
    `<a href="https://www.google.com/search?tbm=isch&q=${busca}" target="_blank" rel="noopener">Ver imagens de referência</a>`;
}

const TELAS = {
  painel:    telaPainel,
  estoque:   telaEstoque,
  posologia: telaPosologia,
  cadastro:  telaCadastro,
};


// ---------- 4. Ações (botões e formulários) ----------

async function cadastrarPessoa(evento) {
  evento.preventDefault();
  await api('/pessoas', 'POST', { nome: evento.target.nome.value });
  desenhar();
}

async function excluirPessoa(id, nome) {
  if (!confirm(`Excluir ${nome} e todos os remédios dela?`)) return;
  await api('/pessoas/' + id, 'DELETE');
  desenhar();
}

async function cadastrarRemedio(evento) {
  evento.preventDefault();
  const campos = Object.fromEntries(new FormData(evento.target));
  const tratamento = campos.trat;

  await api('/meds', 'POST', {
    pessoa_id: campos.pessoa_id,
    nome: campos.nome,
    mg: campos.mg,
    unidade: campos.unidade,
    duracao_dias: tratamento && tratamento !== 'outro' ? Number(tratamento) : null,
    ate: tratamento === 'outro' ? campos.ate : null,
  });
  irParaAba('posologia'); // próximo passo natural: definir a posologia
}

async function salvarPosologia(id) {
  const horarios = [];

  for (const p of PERIODOS) {
    if (!$(`#marca-${id}-${p.chave}`).checked) continue;
    const hora = $(`#hora-${id}-${p.chave}`).value;
    if (!hora || periodoDoHorario(hora) !== p.chave) {
      alert(`O horário da ${p.nome.toLowerCase()} precisa estar entre ${p.min} e ${p.max}.`);
      return;
    }
    horarios.push(hora);
  }
  if (!horarios.length) {
    alert('Marque ao menos um período (manhã, tarde ou noite).');
    return;
  }

  await api(`/meds/${id}/posologia`, 'POST', {
    dose: $('#dose-' + id).value,
    horarios: horarios.join(','),
  });
  desenhar();
}

async function alternarDose(id) {
  await api(`/doses/${id}/alternar`, 'POST');
  desenhar();
}

async function adicionarCaixa(id, sugestao, tipo) {
  const u = UNIDADES[tipo] || UNIDADES.comprimido;
  const qtd = prompt(`Quantas ${u.plural} vêm ${u.embalagem === 'caixa' ? 'nessa caixa' : 'nesse frasco'}?`, sugestao);
  if (qtd && numero(qtd) > 0) {
    await api(`/meds/${id}/caixa`, 'POST', { qtd: numero(qtd) });
    desenhar();
  }
}

async function novoFrasco(id, sugestao) {
  const dias = numero(prompt('Esse frasco dura quantos dias? (ex: 15)', sugestao) || 0);
  if (dias >= 1) {
    await api(`/meds/${id}/frasco`, 'POST', { dias: Math.round(dias) });
    desenhar();
  }
}

async function alternarAcabando(id, valor) {
  await api(`/meds/${id}/acabando`, 'POST', { acabando: valor });
  desenhar();
}

async function definirEstoque(id, atual, tipo) {
  const u = UNIDADES[tipo] || UNIDADES.comprimido;
  const qtd = prompt(`Quantas ${u.plural} você tem agora?`, atual);
  if (qtd !== null && qtd !== '' && numero(qtd) >= 0) {
    await api(`/meds/${id}/estoque`, 'POST', { qtd: numero(qtd) });
    desenhar();
  }
}

// ----- Foto do remédio: arquivo, Ctrl+V (imagem ou link) ou campo de link -----

let remedioDaFoto = null; // id do remédio cuja janela de foto está aberta

function abrirFoto(id) {
  remedioDaFoto = id;
  $('#campo-url').value = '';
  $('#dialogo-foto').showModal();
}

function fecharFoto() {
  $('#dialogo-foto').close();
}

$('#dialogo-foto').addEventListener('close', () => { remedioDaFoto = null; });

async function enviarArquivoFoto(arquivo) {
  const id = remedioDaFoto;
  const dados = new FormData();
  dados.append('foto', arquivo);
  await api(`/meds/${id}/foto`, 'POST', dados);
  fecharFoto();
  desenhar();
}

async function usarLinkFoto(url) {
  const id = remedioDaFoto;
  if (!url.trim()) return;
  await api(`/meds/${id}/foto-url`, 'POST', { url });
  fecharFoto();
  desenhar();
}

function escolheuArquivoFoto(campo) {
  if (campo.files[0]) enviarArquivoFoto(campo.files[0]);
  campo.value = '';
}

// Ctrl+V com a janela aberta: imagem copiada ou link copiado
document.addEventListener('paste', (evento) => {
  if (remedioDaFoto === null) return;

  const itens = [...evento.clipboardData.items];
  const imagem = itens.find((i) => i.type.startsWith('image/'));
  if (imagem) {
    evento.preventDefault();
    const extensao = imagem.type.split('/')[1].replace('jpeg', 'jpg');
    enviarArquivoFoto(new File([imagem.getAsFile()], 'colada.' + extensao, { type: imagem.type }));
    return;
  }

  const texto = evento.clipboardData.getData('text').trim();
  if (/^https?:\/\//.test(texto)) {
    evento.preventDefault();
    usarLinkFoto(texto);
  }
});

let duracaoMedId = null;

function abrirDuracao(id) {
  const med = pessoas.flatMap((p) => p.meds).find((m) => m.id === id);
  duracaoMedId = id;
  $('#duracao-info').innerHTML = `${nomeComMg(med)} · iniciou em ${dataBr(new Date(med.inicio.slice(0, 10) + 'T00:00'))}`
    + ` · hoje dura ${med.duracao_dias} dia(s), até ${dataBr(ultimoDiaTratamento(med))}.`;
  $('#campo-dias').value = med.duracao_dias;
  $('#campo-ate-duracao').value = '';
  $('#dialogo-duracao').showModal();
}

async function salvarDuracao() {
  const dias = $('#campo-dias').value;
  const ate = $('#campo-ate-duracao').value;
  if (!dias && !ate) { alert('Informe a duração em dias ou a data final.'); return; }
  await api(`/meds/${duracaoMedId}/duracao`, 'POST', ate ? { ate } : { dias: Number(dias) });
  $('#dialogo-duracao').close();
  desenhar();
}

async function tornarContinuo() {
  if (!confirm('Tornar este remédio de uso contínuo (sem data para acabar)?')) return;
  await api(`/meds/${duracaoMedId}/duracao`, 'POST', { continuo: true });
  $('#dialogo-duracao').close();
  desenhar();
}

async function alternarAtivo(id, ativo) {
  await api(`/meds/${id}/ativo`, 'POST', { ativo });
  desenhar();
}

async function excluirRemedio(id) {
  if (!confirm('Excluir remédio e histórico?')) return;
  await api('/meds/' + id, 'DELETE');
  desenhar();
}

async function baixarCatalogo() {
  $('#sugestoes').textContent = 'Baixando…';
  const r = await api('/catalogo/atualizar', 'POST');
  $('#sugestoes').textContent = `${r.n} medicamentos carregados. Digite o nome de novo.`;
}

async function testarAlertas() {
  const r = await api('/alertas/testar', 'POST');
  alert(r.msgs.length ? r.msgs.join('\n') : 'Nada precisa de atenção agora.');
}


// ---------- 5. Início ----------

async function iniciar() {
  montarMenu();
  const config = await api('/config');
  LIMITE_DIAS = config.limite_dias;
  await desenhar();
}

iniciar();

// Atualiza o estoque sozinho a cada minuto (só nessa aba, para não apagar o que você digita)
setInterval(() => {
  const digitando = document.activeElement && document.activeElement.id === 'busca-estoque';
  if (abaAtual === 'estoque' && !digitando) desenhar();
}, 60000);