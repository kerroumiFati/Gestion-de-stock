// Achats - remplir le select fournisseur simplement
(function($){
  const DEBUG = true; function dbg(...a){ if(DEBUG) try{ console.log('[Achat]', ...a);}catch(e){} }
  const API_FOURNISSEURS = '/API/fournisseurs/';
  const API_PRODUITS = '/API/produits/';
  const API_ENTREPOTS = '/API/entrepots/';

  let achatsDataTable = null;
  let allAchats = []; // Store all achats for search/pagination
  let currentPage = 1;
  let itemsPerPage = 25;

  function asList(data){
    if(Array.isArray(data)) return data;
    if(data && Array.isArray(data.results)) return data.results;
    if(data && typeof data === 'object') return Object.values(data);
    return [];
  }

  // CSRF helpers
  function getCookie(name){
    var match = document.cookie.match(new RegExp('(^| )' + name + '=([^;]+)'));
    return match ? decodeURIComponent(match[2]) : null;
  }
  function getCSRFToken(){
    return getCookie('csrftoken') || (document.querySelector('input[name="csrfmiddlewaretoken"]') && document.querySelector('input[name="csrfmiddlewaretoken"]').value) || '';
  }

  function loadFournisseurs(){
    const $sel = $('#fournisseur');
    if(!$sel.length){ dbg('loadFournisseurs: #fournisseur not found, skip'); return; }
    // garder la première option
    const first = $sel.find('option').first().clone();
    $sel.empty().append(first);

    $.ajax({ url: API_FOURNISSEURS + '?page_size=1000', method: 'GET', dataType: 'json' })
      .done(function(data){
        const list = asList(data);
        dbg('loadFournisseurs: size =', list.length, list);
        let defaultId = null;
        list.forEach(function(f){
          // Fournisseur utilise 'libelle' au lieu de nom/prenom
          const label = f.libelle || ('Fournisseur #' + f.id);
          const $opt = $('<option>').val(f.id).text(label).appendTo($sel);
          // detect a "Divers" fournisseur by name
          const nameLc = (label || '').toLowerCase();
          if(defaultId === null && (nameLc === 'divers' || nameLc === 'fournisseur divers' || nameLc.includes('divers'))){
            defaultId = f.id;
          }
        });
        if(defaultId !== null){ $sel.val(defaultId); }
      })
      .fail(function(xhr){
        dbg('loadFournisseurs: fail', xhr.status, xhr.responseText || xhr.statusText);
      });
  }

  // Colisage (unités par carton) des produits : pré-remplit « Pièces par carton » en achat par carton
  var colisageParProduit = {};
  function prefillColisage(){
    if(($('#unite_achat').val()||'') !== 'carton') return;
    var pid = String($('#sproduit').val()||'');
    if(!pid) return;
    function appliquer(upc){
      upc = parseInt(upc, 10);
      if(upc > 0 && String($('#sproduit').val()||'') === pid){
        $('#pieces_par_carton').val(upc);
        if(typeof window.calculateAchatTotal === 'function') window.calculateAchatTotal();
      }
    }
    if(colisageParProduit[pid] !== undefined){ appliquer(colisageParProduit[pid]); return; }
    $.ajax({ url: API_PRODUITS + encodeURIComponent(pid) + '/', method: 'GET', dataType: 'json' })
      .done(function(p){ colisageParProduit[pid] = parseInt(p && p.unites_par_carton, 10) || 0; appliquer(colisageParProduit[pid]); });
  }
  window.achatPrefillColisage = prefillColisage;

  function loadProduits(query){
    const $sel = $('#sproduit');
    if(!$sel.length){ dbg('loadProduits: #sproduit not found, skip'); return; }
    const first = $sel.find('option').first().clone();
    $sel.empty().append(first);

    let url = API_PRODUITS + '?page_size=1000';
    if(query && query.trim()){
      url = API_PRODUITS + 'search/?q=' + encodeURIComponent(query.trim());
    }

    $.ajax({ url: url, method: 'GET', dataType: 'json' })
      .done(function(data){
        const list = asList(data);
        dbg('loadProduits: size =', list.length, list);
        list.forEach(function(p){
          const label = (p.reference ? (p.reference + ' - ') : '') + (p.designation || 'Produit #' + p.id);
          $('<option>').val(p.id).text(label).appendTo($sel);
          if(p.unites_par_carton !== undefined) colisageParProduit[String(p.id)] = parseInt(p.unites_par_carton, 10) || 0;
        });
        // si un seul résultat, sélectionner automatiquement
        if(list.length === 1){ $sel.val(list[0].id); }
      })
      .fail(function(xhr){ dbg('loadProduits: fail', xhr.status, xhr.responseText || xhr.statusText); });
  }

  function loadWarehouses(){
    const $sel = $('#warehouse');
    if(!$sel.length){ dbg('loadWarehouses: #warehouse not found, skip'); return; }
    const first = $sel.find('option').first().clone();
    $sel.empty().append(first);

    $.ajax({ url: API_ENTREPOTS, method: 'GET', dataType: 'json' })
      .done(function(data){
        const list = asList(data).filter(function(w){ return w.is_active !== false; });
        dbg('loadWarehouses: size =', list.length, list);
        let defaultId = null;
        list.forEach(function(w){
          const label = (w.code ? (w.code + ' - ') : '') + (w.name || ('Entrepôt #' + w.id));
          const $opt = $('<option>').val(w.id).text(label).appendTo($sel);
          if(defaultId === null) defaultId = w.id;
        });
        if(defaultId !== null){ $sel.val(defaultId); }
      })
      .fail(function(xhr){ dbg('loadWarehouses: fail', xhr.status, xhr.responseText || xhr.statusText); });
  }

  function bindProduitFilters(){
    const $ref = $('#ref');
    const $code = $('#codebar');
    const $sel = $('#sproduit');
    if(!$sel.length) return;

    // initial load
    loadProduits();

    function doSearch(){
      const q = ($ref.val()||'').toString().trim() || ($code.val()||'').toString().trim();
      loadProduits(q);
    }

    let t; function debounced(){ clearTimeout(t); t = setTimeout(doSearch, 300); }
    $ref.on('input', debounced);
    $code.on('input', debounced);
  }

  function normalizeNumberToFloat(str){
    if(str == null) return NaN; let s = (''+str).trim(); if(!s) return NaN; s = s.replace(/\s+/g,'');
    if(s.includes(',') && s.includes('.')){ s = s.replace(/\./g,''); s = s.replace(',', '.'); }
    else if(s.includes(',')){ s = s.replace(',', '.'); }
    s = s.replace(/[^0-9\.-]/g,''); const v = parseFloat(s); return isNaN(v) ? NaN : v;
  }

  function buildAchatPayload(){
    const uniteAchat = ($('#unite_achat').val()||'piece').toString();

    // En mode carton, prix_achat contient le prix unitaire calculé
    // En mode pièce, prix_achat contient le prix unitaire saisi
    const prixStr = ($('#prix_achat').val()||'').toString();
    const prix = normalizeNumberToFloat(prixStr);

    // Calculer la quantité totale en pièces
    let quantiteTotale = 0;
    if(uniteAchat === 'carton'){
      const qteCarton = parseInt(($('#qte_carton').val()||'0').toString(), 10);
      const piecesParCarton = parseInt(($('#pieces_par_carton').val()||'1').toString(), 10);
      quantiteTotale = qteCarton * piecesParCarton;
    } else {
      quantiteTotale = parseInt(($('#quantite').val()||'0').toString(), 10);
    }

    const data = {
      date_Achat: ($('#datea').val()||'').toString().slice(0,10),
      date_expiration: ($('#dateexp').val()||'').toString().slice(0,10) || null,
      unite_achat: uniteAchat,
      quantite: quantiteTotale,
      pieces_par_carton: parseInt(($('#pieces_par_carton').val()||'1').toString(), 10),
      prix_achat: isNaN(prix) ? 0 : prix,
      fournisseur: parseInt(($('#fournisseur').val()||'0').toString(), 10) || null,
      produit: parseInt(($('#sproduit').val()||'0').toString(), 10) || null,
      warehouse: parseInt(($('#warehouse').val()||'0').toString(), 10) || null
    };
    if(!data.fournisseur) delete data.fournisseur;
    if(!data.produit) delete data.produit;
    if(!data.warehouse) delete data.warehouse;
    if(!data.date_expiration) data.date_expiration = null; // explicit null
    return data;
  }

  function createAchat(){
    const payload = buildAchatPayload();
    if(!payload.produit){ alert('Veuillez sélectionner un produit'); return; }
    if(!payload.fournisseur){ alert('Veuillez sélectionner un fournisseur'); return; }
    if(!payload.quantite || payload.quantite <= 0){ alert('Quantité invalide'); return; }
    return $.ajax({ url:'/API/achats/', method:'POST', contentType:'application/json', headers:{ 'X-CSRFToken': getCSRFToken() }, data: JSON.stringify(payload) })
      .done(function(){
        alert('Achat ajouté');
        // refresh table
        loadAchats();
        // reset quantity fields (keep date and selections)
        $('#quantite').val('');
        $('#qte_carton').val('0');
        $('#prix_achat').val('');
        $('#prix_carton').val('');
        $('#total_achat').val('');
        $('#ref').val('');
        $('#codebar').val('');
      })
      .fail(function(xhr){ alert((xhr.responseJSON && (xhr.responseJSON.detail||xhr.responseJSON.error)) || 'Erreur ajout achat'); });
  }

  function fetchAchat(id){
    return $.ajax({ url: '/API/achats/' + id + '/', method: 'GET', dataType: 'json' });
  }

  function updateAchat(id){
    const payload = buildAchatPayload();
    if(!payload.quantite || payload.quantite <= 0){ alert('Quantité invalide'); return; }
    return $.ajax({ url:'/API/achats/' + id + '/', method:'PUT', contentType:'application/json', headers:{ 'X-CSRFToken': getCSRFToken() }, data: JSON.stringify(payload) })
      .done(function(){
        alert('Achat mis à jour');
        loadAchats();
        resetEditMode();
      })
      .fail(function(xhr){ alert((xhr.responseJSON && (xhr.responseJSON.detail||xhr.responseJSON.error)) || 'Erreur mise à jour achat'); });
  }

  function deleteAchat(id){
    if(!confirm('Confirmer la suppression de cet achat ?')) return;
    return $.ajax({ url:'/API/achats/' + id + '/', method:'DELETE', headers:{ 'X-CSRFToken': getCSRFToken() } })
      .done(function(){
        loadAchats();
      })
      .fail(function(xhr){ alert((xhr.responseJSON && (xhr.responseJSON.detail||xhr.responseJSON.error)) || 'Erreur suppression achat'); });
  }

  function enterEditMode(achat){
    try {
      if(achat.date_Achat) $('#datea').val((achat.date_Achat||'').toString().slice(0,10));
      if(achat.date_expiration) $('#dateexp').val((achat.date_expiration||'').toString().slice(0,10)); else $('#dateexp').val('');

      // Gérer unite_achat et champs liés
      const uniteAchat = achat.unite_achat || 'piece';
      $('#unite_achat').val(uniteAchat);
      // Afficher les bons champs AVANT de les remplir (le changement d'unité vide les champs)
      if(typeof toggleAchatParCarton === 'function') toggleAchatParCarton();

      if(uniteAchat === 'carton'){
        // Mode carton: calculer qte_carton à partir de la quantité totale
        const piecesParCarton = achat.pieces_par_carton || 1;
        const qteCarton = Math.floor(achat.quantite / piecesParCarton);
        $('#qte_carton').val(qteCarton);
        $('#pieces_par_carton').val(piecesParCarton);
        // Calculer le prix par carton à partir du prix unitaire
        const prixCarton = (achat.prix_achat || 0) * piecesParCarton;
        $('#prix_carton').val(prixCarton.toFixed(2));
      } else {
        // Mode pièce
        $('#quantite').val(achat.quantite);
        $('#prix_achat').val(achat.prix_achat);
      }

      if(achat.fournisseur) $('#fournisseur').val(achat.fournisseur);
      if(achat.produit) $('#sproduit').val(achat.produit);
      if(achat.warehouse) $('#warehouse').val(achat.warehouse);

      // Recalculate totals
      if(typeof calculateAchatTotal === 'function') calculateAchatTotal();
    } catch(e) { dbg('enterEditMode error:', e); }
    $('#id').val(achat.id);
    $('#section-achat #btn').text('Mettre à jour').attr('data-mode','edit');
    $('#tachat tr').removeClass('pa-edition');
    $('#tachat [data-action="edit"][data-id="'+achat.id+'"]').closest('tr').addClass('pa-edition');
    const el = document.getElementById('section-achat');
    if(el && el.scrollIntoView) el.scrollIntoView({behavior:'smooth', block:'start'});
  }

  function resetEditMode(){
    $('#id').val('');
    $('#section-achat #btn').text('Ajouter').attr('data-mode','add');
    $('#tachat tr').removeClass('pa-edition');
    // Reset carton mode fields
    $('#unite_achat').val('piece');
    $('#qte_carton').val('0');
    $('#pieces_par_carton').val('1');
    $('#prix_carton').val('');
    // Trigger toggle to reset field visibility
    if(typeof toggleAchatParCarton === 'function') toggleAchatParCarton();
  }

  function renderAchats(list){
    dbg('renderAchats called with list:', list);
    allAchats = (list || []).slice().sort(function(x, y){
      return String(y.date_Achat || '').localeCompare(String(x.date_Achat || '')) || (Number(y.id) || 0) - (Number(x.id) || 0);
    });
    dbg('Total achats:', allAchats.length);
    filterAndRenderAchats();
  }

  function filterAndRenderAchats(){
    const searchTerm = ($('#achat-search-input').val() || '').toLowerCase();
    let filtered = allAchats;

    // Apply search filter
    if(searchTerm){
      filtered = allAchats.filter(function(a){
        const searchable = [
          a.id,
          a.date_Achat,
          a.fournisseur_nom,
          a.fournisseur_prenom,
          a.fournisseur_libelle,
          a.produit_reference,
          a.produit_designation
        ].join(' ').toLowerCase();
        return searchable.includes(searchTerm);
      });
    }

    const totalPages = Math.ceil(filtered.length / itemsPerPage);
    const startIdx = (currentPage - 1) * itemsPerPage;
    const endIdx = startIdx + itemsPerPage;
    const pageData = filtered.slice(startIdx, endIdx);

    renderAchatsTable(pageData);
    renderPagination(filtered.length, totalPages);
  }

  function renderAchatsTable(list){
    const $tbody = $('#tachat tbody#table-content');
    if(!$tbody.length){
      dbg('renderAchatsTable: tbody not found!');
      return;
    }

    $tbody.empty();
    if(!list || !list.length){
      $tbody.append('<tr><td colspan="7" class="text-center text-muted py-5"><i class="fas fa-inbox fa-2x d-block mb-2" style="opacity:.5"></i>Aucun achat</td></tr>');
      return;
    }

    dbg('renderAchatsTable: Rendering', list.length, 'rows');
    const esc = function(t){ return String(t == null ? '' : t).replace(/[&<>"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); };
    const fmt = function(n){ n = parseFloat(n); return (isNaN(n) ? 0 : n).toLocaleString('fr-FR', {minimumFractionDigits:2, maximumFractionDigits:2}); };
    const editId = $('#section-achat #id').val();
    list.forEach(function(a){
      const tr = $('<tr>');
      if(editId && String(editId) === String(a.id)) tr.addClass('pa-edition');
      const sym = a.currency_symbol || 'DA';
      const pieces = a.quantite_pieces || a.quantite || 0;
      let qteSous = '';
      if(a.unite_achat === 'carton' && a.pieces_par_carton > 0){
        const nb = Math.floor(pieces / a.pieces_par_carton);
        qteSous = nb + ' ct × ' + a.pieces_par_carton;
      }
      let dateTxt = a.date_Achat || '';
      const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(dateTxt);
      if(m) dateTxt = m[3] + '/' + m[2] + '/' + m[1];
      var fournisseurTxt = (a.fournisseur_nom||'') + (a.fournisseur_prenom?(' '+a.fournisseur_prenom):'');
      if(!fournisseurTxt && a.fournisseur_libelle) fournisseurTxt = a.fournisseur_libelle;

      tr.append('<td style="white-space:nowrap">'+esc(dateTxt)+'<div class="pa-sous">#'+esc(a.id)+'</div></td>');
      tr.append('<td><div class="pa-nom">'+esc(a.produit_designation || a.produit || '')+'</div><div class="pa-sous">'+esc(a.produit_reference || '')+'</div></td>');
      tr.append('<td>'+esc(fournisseurTxt || a.fournisseur || '')+'</td>');
      tr.append('<td class="text-right"><b>'+Number(pieces).toLocaleString('fr-FR')+'</b>'+(qteSous ? '<div class="pa-sous">'+esc(qteSous)+'</div>' : '')+'</td>');
      tr.append('<td class="text-right">'+fmt(a.prix_unitaire_piece || a.prix_achat)+' <span class="pa-sous">'+esc(sym)+'</span></td>');
      tr.append('<td class="text-right"><b>'+fmt(a.total_achat)+'</b> <span class="pa-sous">'+esc(sym)+'</span></td>');
      tr.append('<td class="text-right" style="white-space:nowrap">'+
        '<button class="btn btn-outline-primary pa-act mr-1" data-action="edit" data-id="'+esc(a.id)+'" title="Modifier" aria-label="Modifier"><i class="fas fa-pen"></i></button>'+
        '<button class="btn btn-outline-danger pa-act" data-action="delete" data-id="'+esc(a.id)+'" title="Supprimer" aria-label="Supprimer"><i class="fas fa-trash-alt"></i></button></td>');
      $tbody.append(tr);
    });
  }

  function renderPagination(totalItems, totalPages){
    const $pagination = $('#achat-pagination');
    if(!$pagination.length) return;

    $pagination.empty();

    const infoText = 'Affichage de ' + ((currentPage-1)*itemsPerPage + 1) + ' à ' +
                     Math.min(currentPage*itemsPerPage, totalItems) + ' sur ' + totalItems + ' achats';

    let html = '<div class="d-flex justify-content-between align-items-center">';
    html += '<div class="text-muted">' + infoText + '</div>';
    html += '<div class="btn-group">';

    if(currentPage > 1){
      html += '<button class="btn btn-sm btn-outline-secondary" onclick="goToAchatPage(1)">Premier</button>';
      html += '<button class="btn btn-sm btn-outline-secondary" onclick="goToAchatPage('+(currentPage-1)+')">Précédent</button>';
    }

    for(let i = Math.max(1, currentPage-2); i <= Math.min(totalPages, currentPage+2); i++){
      const active = i === currentPage ? 'active' : '';
      html += '<button class="btn btn-sm btn-outline-secondary '+active+'" onclick="goToAchatPage('+i+')">'+i+'</button>';
    }

    if(currentPage < totalPages){
      html += '<button class="btn btn-sm btn-outline-secondary" onclick="goToAchatPage('+(currentPage+1)+')">Suivant</button>';
      html += '<button class="btn btn-sm btn-outline-secondary" onclick="goToAchatPage('+totalPages+')">Dernier</button>';
    }

    html += '</div></div>';
    $pagination.html(html);
  }

  window.goToAchatPage = function(page){
    currentPage = page;
    filterAndRenderAchats();
  };

  window.filterAndRenderAchats = filterAndRenderAchats;

  function loadAchats(){
    const url = '/API/achats/?page_size=1000';
    return $.ajax({ url:url, method:'GET', dataType:'json' })
      .done(function(data){
        dbg('loadAchats data received:', data);
        const list = Array.isArray(data)?data:(data.results||data||[]);
        dbg('loadAchats list to render:', list, 'length:', list.length);
        renderAchats(list);
      })
      .fail(function(xhr){
        dbg('loadAchats failed', xhr.status, xhr.responseText||xhr.statusText);
        console.warn('loadAchats failed', xhr.status, xhr.responseText||xhr.statusText);
      });
  }

  function updateTotalAchat(){
    const qty = parseInt(($('#quantite').val()||'0').toString(), 10) || 0;
    const p = normalizeNumberToFloat($('#prix_achat').val()||'0');
    const total = (isNaN(p)?0:p) * qty;
    $('#total_achat').val(total.toFixed(2));
  }

  function init(){
    if(!document.getElementById('tachat')){ dbg('init: achats page not detected, skip'); return; }
    // Set default date to today's system date if empty
    var $date = $('#datea');
    if($date.length && (!$date.val() || $date.val()==='')){
      try {
        var tzOffset = (new Date()).getTimezoneOffset() * 60000;
        var localISODate = (new Date(Date.now() - tzOffset)).toISOString().slice(0,10);
        $date.val(localISODate);
      } catch(e) { try{ $date.val(new Date().toISOString().slice(0,10)); }catch(_){} }
    }
    // bind add/update button
    $(document).off('click', '#section-achat #btn').on('click', '#section-achat #btn', function(){
      var mode = $(this).attr('data-mode') || 'add';
      var id = $('#id').val();
      if(mode === 'edit' && id){ updateAchat(id); } else { createAchat(); }
    });
    // bind table actions (edit/delete)
    $(document).off('click', '#tachat [data-action="delete"]').on('click', '#tachat [data-action="delete"]', function(){
      var id = $(this).data('id');
      deleteAchat(id);
    });
    $(document).off('click', '#tachat [data-action="edit"]').on('click', '#tachat [data-action="edit"]', function(){
      var id = $(this).data('id');
      fetchAchat(id).done(function(data){ enterEditMode(data); });
    });
    // reactive total calc
    $(document).off('input', '#quantite, #prix_achat').on('input', '#quantite, #prix_achat', updateTotalAchat);
    // produit choisi -> Colisage pré-rempli (mode carton)
    $(document).off('change.colisage').on('change.colisage', '#section-achat #sproduit', prefillColisage);
    loadFournisseurs();
    loadWarehouses();
    bindProduitFilters();
    loadAchats();
  }

  $(document).ready(init);
  document.addEventListener('fragment:loaded', function(e){ if(e && e.detail && e.detail.name==='achat'){ init(); } });
})(jQuery);
