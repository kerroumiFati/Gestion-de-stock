/* Mouvements UI logic: load products, handle filter, and submit movement forms */
(function(){
  const apiBase = '/API';
  const $ = window.jQuery;
  let mouvementsDataTable = null;

  function notify(type, msg){
    const cls = type === 'success' ? 'alert-success' : type === 'warning' ? 'alert-warning' : 'alert-danger';
    const box = $('<div>').addClass('alert '+cls+' alert-dismissible fade show').text(msg);
    box.append('<button type="button" class="close" data-dismiss="alert" aria-label="Close"><span aria-hidden="true">&times;</span></button>');
    $('#results-count').closest('.container-fluid, .card-body').find('#mv_messages').remove();
    const container = $('<div id="mv_messages" class="my-2"></div>').append(box);
    $('.card-body').first().prepend(container);
  }

  function loadProducts(selectors){
    return $.get(apiBase + '/produits/').then(function(items){
      if(window.CartonInput){ window.CartonInput.prime(items); }
      const opts = ['<option value="">Sélectionner</option>'];
      const mvOpts = ['<option value="">Tous</option>'];
      items.forEach(p => {
        const label = `${p.reference} - ${p.designation}`;
        opts.push(`<option value="${p.id}">${label}</option>`);
        mvOpts.push(`<option value="${p.id}">${label}</option>`);
      });
      // mouvement filter select
      if ($('#mv_prod').length){ $('#mv_prod').html(mvOpts.join('')); }
      // form selects
      (selectors || []).forEach(sel => { $(sel).html(opts.join('')); });
    });
  }

  function loadWarehouses(selectors){
    return $.get(apiBase + '/entrepots/').then(function(items){
      const opts = ['<option value="">Sélectionner</option>'];
      items.forEach(w => { opts.push(`<option value="${w.id}">${w.code} - ${w.name}</option>`); });
      (selectors || []).forEach(sel => { $(sel).html(opts.join('')); });
    });
  }

  function loadFournisseurs(selectors){
    return $.get(apiBase + '/fournisseurs/').then(function(items){
      const opts = ['<option value="">Sélectionner un fournisseur</option>'];
      items.forEach(f => { opts.push(`<option value="${f.id}">${f.libelle}</option>`); });
      (selectors || []).forEach(sel => { $(sel).html(opts.join('')); });
    });
  }

  function getDeltaBadge(delta) {
    if (delta > 0) {
      return `<span class="badge badge-success">+${delta}</span>`;
    } else if (delta < 0) {
      return `<span class="badge badge-danger">${delta}</span>`;
    }
    return `<span class="badge badge-secondary">${delta}</span>`;
  }

  function getSourceBadge(source) {
    const colors = {
      'BL': 'primary', 'BC': 'info', 'ACHAT': 'success', 'INV': 'warning',
      'CORR': 'secondary', 'TRANS': 'info', 'PERTE': 'danger', 'CASSE': 'danger',
      'EXP': 'warning', 'SAMPLE': 'purple', 'DON': 'pink', 'CONS': 'orange',
      'VENTE': 'primary', 'RETOUR': 'danger'
    };
    const color = colors[source] || 'secondary';
    return `<span class="badge badge-${color}">${source || ''}</span>`;
  }

  function reloadJournal(){
    const params = {};
    const prod = $('#mv_prod').val();
    const src = $('#mv_src').val();
    const after = $('#mv_after').val();
    const before = $('#mv_before').val();
    const wh = $('#mv_wh').val();
    if (prod) params.produit = prod;
    if (src) params.source = src;
    if (wh) params.warehouse = wh;
    if (after) params.date_after = new Date(after).toISOString();
    if (before) params.date_before = new Date(before).toISOString();

    console.log('[Mouvements.js] Loading journal with params:', params);

    return $.get(apiBase + '/mouvements/', params).then(function(rows){
      console.log('[Mouvements.js] Loaded rows:', rows.length);

      let totalIn = 0, totalOut = 0;

      // Préparer les données pour DataTables
      const tableData = rows.map(r => {
        const d = new Date(r.date);
        const delta = Number(r.delta);
        if (delta > 0) totalIn += delta; else totalOut += Math.abs(delta);

        // Bouton d'impression pour les retours fournisseur
        let actionsHtml = '';
        if (r.source === 'RETOUR') {
          // Stocker les données dans des attributs data-*
          const dataAttrs = `
            data-id="${r.id || ''}"
            data-date="${d.toLocaleString('fr-FR')}"
            data-produit="${r.produit_reference ? r.produit_reference + ' - ' + (r.produit_designation || '') : r.produit}"
            data-quantite="${Math.abs(delta)}"
            data-entrepot="${r.warehouse_code ? r.warehouse_code + ' - ' + (r.warehouse_name || '') : ''}"
            data-ref="${r.ref_id || ''}"
            data-note="${(r.note || '').replace(/"/g, '&quot;')}"
          `.trim();

          actionsHtml = `<button class="btn btn-sm btn-primary btn-print-retour" ${dataAttrs} title="Imprimer">
            <i class="fa fa-print"></i>
          </button>`;
        }

        // Utiliser un timestamp pour le tri et afficher la date formatée
        // DataTables peut trier correctement avec @data-order
        const timestamp = d.getTime();
        const dateDisplay = `<span data-order="${timestamp}">${d.toLocaleString('fr-FR')}</span>`;

        return [
          dateDisplay,
          r.produit_reference ? `${r.produit_reference} - ${r.produit_designation || ''}` : r.produit,
          r.warehouse_code ? `${r.warehouse_code} - ${r.warehouse_name||''}` : '',
          getDeltaBadge(delta),
          getSourceBadge(r.source),
          r.ref_id || '',
          r.note || '',
          actionsHtml
        ];
      });

      // Détruire l'ancienne instance DataTables si elle existe
      if (mouvementsDataTable) {
        mouvementsDataTable.destroy();
        mouvementsDataTable = null;
      }

      // Vider le tbody
      $('#tmouv tbody').empty();

      // Créer un plugin de tri pour data-order si pas déjà fait
      if (!$.fn.dataTable.ext.order['dom-data-order']) {
        $.fn.dataTable.ext.order['dom-data-order'] = function(settings, col) {
          return this.api().column(col, {order:'index'}).nodes().map(function(td, i) {
            const span = $(td).find('span[data-order]');
            return span.length ? parseInt(span.attr('data-order')) : 0;
          });
        };
      }

      // Initialiser DataTables avec les nouvelles données
      mouvementsDataTable = $('#tmouv').DataTable({
        data: tableData,
        destroy: true,
        language: {
          processing: "Traitement en cours...",
          search: "Rechercher&nbsp;:",
          lengthMenu: "Afficher _MENU_ &eacute;l&eacute;ments",
          info: "Affichage de l'&eacute;l&eacute;ment _START_ &agrave; _END_ sur _TOTAL_ &eacute;l&eacute;ments",
          infoEmpty: "Affichage de l'&eacute;l&eacute;ment 0 &agrave; 0 sur 0 &eacute;l&eacute;ments",
          infoFiltered: "(filtr&eacute; de _MAX_ &eacute;l&eacute;ments au total)",
          infoPostFix: "",
          loadingRecords: "Chargement en cours...",
          zeroRecords: "Aucun &eacute;l&eacute;ment &agrave; afficher",
          emptyTable: "Aucun mouvement trouvé",
          paginate: {
            first: "Premier",
            previous: "Pr&eacute;c&eacute;dent",
            next: "Suivant",
            last: "Dernier"
          },
          aria: {
            sortAscending: ": activer pour trier la colonne par ordre croissant",
            sortDescending: ": activer pour trier la colonne par ordre d&eacute;croissant"
          }
        },
        order: [[0, 'desc']],
        columnDefs: [
          {
            targets: 0,
            type: 'html-num',
            orderDataType: 'dom-data-order'
          },
          { targets: [3, 4], className: 'text-center' }
        ],
        pageLength: 25,
        lengthMenu: [[10, 25, 50, 100, -1], [10, 25, 50, 100, "Tous"]]
      });

      $('#results-count').text(`${rows.length} lignes`);
      $('#total-entrees').text(totalIn);
      $('#total-sorties').text(totalOut);
      $('#solde').text(totalIn - totalOut);

    }).catch(function(err){
      notify('error', 'Erreur lors du chargement du journal');
      console.error('[Mouvements.js] Error:', err);
    });
  }

  function setupFilter(){
    $('#mv_filter').on('click', function(){ reloadJournal(); });
    $('#mv_refresh').on('click', function(){
      // Animation de rotation de l'icône pendant le rechargement
      const btn = $(this);
      const icon = btn.find('i');
      icon.addClass('fa-spin');
      reloadJournal().always(function(){   // promesse jQuery : .always (pas de .finally)
        icon.removeClass('fa-spin');
      });
    });
    $('#mv_reset').on('click', function(){
      // Reset hidden selects
      $('#mv_prod').val('');
      $('#mv_src').val('');
      $('#mv_after').val('');
      $('#mv_before').val('');
      $('#mv_wh').val('');

      // Reset custom selects triggers text
      resetCustomSelectTrigger('customSelectMvProd', 'Tous');
      resetCustomSelectTrigger('customSelectMvWh', 'Tous');

      reloadJournal();
    });
    $('#mv_export').on('click', function(){
      // Export CSV depuis DataTables
      if (mouvementsDataTable) {
        const headers = [];
        $('#tmouv thead tr th').each(function(){ headers.push($(this).text()); });
        let csv = headers.join(',') + '\n';

        // Utiliser les données de DataTables
        mouvementsDataTable.rows().every(function(){
          const data = this.data();
          const cols = data.map(function(cell){
            // Retirer les balises HTML pour l'export
            let t = $('<div>').html(cell).text().replace(/"/g,'""');
            if (t.indexOf(',')>=0) t = '"'+t+'"';
            return t;
          });
          csv += cols.join(',') + '\n';
        });

        const blob = new Blob([csv], {type:'text/csv;charset=utf-8;'});
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url; a.download = 'mouvements.csv'; a.click();
        URL.revokeObjectURL(url);
      }
    });
  }

  function resetCustomSelectTrigger(containerId, defaultText) {
    const container = document.getElementById(containerId);
    if (container) {
      const trigger = container.querySelector('.custom-select-trigger');
      if (trigger) {
        const selectedText = trigger.querySelector('.selected-text');
        if (selectedText) {
          selectedText.textContent = defaultText;
          selectedText.classList.add('placeholder');
        }
      }
      // Reset selected state in options
      const options = container.querySelectorAll('.custom-select-option');
      options.forEach(function(opt) {
        opt.classList.toggle('selected', opt.getAttribute('data-value') === '');
      });
    }
  }

  function getCookie(name){
    const value = `; ${document.cookie}`;
    const parts = value.split(`; ${name}=`);
    if (parts.length === 2) return parts.pop().split(';').shift();
  }
  function postJSON(url, data){
    const csrftoken = getCookie('csrftoken');
    return $.ajax({
      url,
      method:'POST',
      data: JSON.stringify(data),
      contentType:'application/json',
      headers: csrftoken ? {'X-CSRFToken': csrftoken} : {}
    });
  }

  function setupTransfer(){
    // Liste de produits d'un même transfert (envoyés ensemble, même référence)
    let lignesTransfert = [];
    function renderLignesTransfert(){
      const $tb = $('#mv_transfer_lignes').empty();
      lignesTransfert.forEach(function(l, i){
        const $tr = $('<tr>');
        $tr.append($('<td>').text(l.label));
        $tr.append($('<td class="text-center">').text(l.quantite));
        $tr.append($('<td class="text-center">').append(
          $('<button type="button" class="btn btn-sm btn-link text-danger p-0" title="Retirer">&times;</button>')
            .on('click', function(){ lignesTransfert.splice(i, 1); renderLignesTransfert(); })));
        $tb.append($tr);
      });
      $('#mv_transfer_lignes_box').toggle(lignesTransfert.length > 0);
    }
    // Ligne en cours de saisie : null si vide, {erreur} si invalide
    function ligneSaisie(){
      const produit = $('#mv_transfer_produit').val();
      const brut = String($('#mv_transfer_qty').val() || '').trim();
      if (!produit && !brut) return null;
      // Liste déjà commencée et quantité vide : le produit resté sélectionné après « Ajouter à la
      // liste » n'est pas une nouvelle ligne (sinon « Enregistrer » refusait le transfert)
      if (!brut && lignesTransfert.length) return null;
      const quantite = Number(brut);
      if (!produit) return { erreur: 'Sélectionnez un produit' };
      if (!Number.isInteger(quantite) || quantite <= 0) return { erreur: 'La quantité doit être un nombre entier supérieur à 0' };
      return { produit: produit, quantite: quantite, label: $('#mv_transfer_produit option:selected').text() || ('Produit #' + produit) };
    }
    $('#mv_transfer_add').on('click', function(){
      const l = ligneSaisie();
      if (!l) return notify('error', 'Sélectionnez un produit et une quantité');
      if (l.erreur) return notify('error', l.erreur);
      const deja = lignesTransfert.find(function(x){ return String(x.produit) === String(l.produit); });
      if (deja) { deja.quantite += l.quantite; } else { lignesTransfert.push(l); }
      $('#mv_transfer_qty').val('');
      renderLignesTransfert();
    });
    $('#mv_transfer_submit').on('click', function(){
      const from_warehouse = $('#mv_transfer_from').val();
      const to_warehouse = $('#mv_transfer_to').val();
      const note = $('#mv_transfer_note').val();
      const enCours = ligneSaisie();
      if (enCours && enCours.erreur) return notify('error', enCours.erreur);
      const lignes = lignesTransfert.slice();
      if (enCours) {
        const deja = lignes.find(function(x){ return String(x.produit) === String(enCours.produit); });
        if (deja) { lignes[lignes.indexOf(deja)] = Object.assign({}, deja, { quantite: deja.quantite + enCours.quantite }); }
        else { lignes.push(enCours); }
      }
      if (!lignes.length || !from_warehouse || !to_warehouse){ return notify('error', 'Sélectionnez au moins un produit, une quantité et les deux entrepôts'); }
      if (String(from_warehouse) === String(to_warehouse)) { return notify('error', "L'entrepôt de départ et l'entrepôt d'arrivée doivent être différents"); }
      const payload = lignes.length === 1
        ? { produit: lignes[0].produit, quantite: lignes[0].quantite, from_warehouse, to_warehouse, note }
        : { lignes: lignes.map(function(l){ return { produit: l.produit, quantite: l.quantite }; }), from_warehouse, to_warehouse, note };
      postJSON(apiBase + '/mouvements/transfer/', payload)
        .then(function(r){
          notify('success', (r && r.detail ? r.detail : 'Transfert enregistré') + (r && r.reference ? ' (' + r.reference + ')' : ''));
          lignesTransfert = []; renderLignesTransfert(); $('#mv_transfer_qty').val('');
          reloadJournal();
        })
        .catch(function(xhr){
          const msg = (xhr && xhr.responseJSON && (xhr.responseJSON.detail || xhr.responseJSON.error)) || 'Erreur transfert';
          notify('error', msg);
        });
    });
  }

  function setupLoss(){
    $('#mv_loss_submit').on('click', function(){
      const produit = $('#mv_loss_produit').val();
      const quantite = parseFloat($('#mv_loss_qty').val() || '0');
      const type = $('#mv_loss_type').val();
      const note = $('#mv_loss_note').val();
      const warehouse = $('#mv_loss_warehouse').val();
      if (!produit || quantite <= 0 || !warehouse){ return notify('error', 'Sélectionnez produit, quantité > 0 et entrepôt'); }
      postJSON(apiBase + '/mouvements/loss/', { produit, quantite, type, note, warehouse })
        .then(function(){ notify('success', 'Sortie (perte/casse/exp) enregistrée'); reloadJournal(); })
        .catch(function(xhr){
          const msg = (xhr && xhr.responseJSON && (xhr.responseJSON.detail || xhr.responseJSON.error)) || 'Erreur enregistrement';
          notify('error', msg);
        });
    });
  }

  function setupOutflow(){
    $('#mv_outflow_submit').on('click', function(){
      const produit = $('#mv_outflow_produit').val();
      const quantite = parseFloat($('#mv_outflow_qty').val() || '0');
      const type = $('#mv_outflow_type').val();
      const note = $('#mv_outflow_note').val();
      const warehouse = $('#mv_outflow_warehouse').val();
      if (!produit || quantite <= 0 || !warehouse){ return notify('error', 'Sélectionnez produit, quantité > 0 et entrepôt'); }
      postJSON(apiBase + '/mouvements/outflow/', { produit, quantite, type, note, warehouse })
        .then(function(){ notify('success', 'Sortie (échantillon/don/consommation) enregistrée'); reloadJournal(); })
        .catch(function(xhr){
          const msg = (xhr && xhr.responseJSON && (xhr.responseJSON.detail || xhr.responseJSON.error)) || 'Erreur enregistrement';
          notify('error', msg);
        });
    });
  }

  function setupReturn(){
    // Définir la date par défaut à aujourd'hui
    const today = new Date().toISOString().split('T')[0];
    $('#mv_return_date').val(today);

    $('#mv_return_submit').on('click', function(){
      const produit = $('#mv_return_produit').val();
      const quantite = parseFloat($('#mv_return_qty').val() || '0');
      const fournisseur = $('#mv_return_fournisseur').val();
      const warehouse = $('#mv_return_warehouse').val();
      const reason = $('#mv_return_reason').val();
      const note = $('#mv_return_note').val();
      const date = $('#mv_return_date').val();

      // Validations
      if (!produit){ return notify('error', 'Veuillez sélectionner un produit'); }
      if (quantite <= 0){ return notify('error', 'La quantité doit être supérieure à 0'); }
      if (!fournisseur){ return notify('error', 'Veuillez sélectionner un fournisseur'); }
      if (!warehouse){ return notify('error', 'Veuillez sélectionner un entrepôt'); }
      if (!reason){ return notify('error', 'Veuillez sélectionner un motif de retour'); }

      // Construire la note complète avec le motif
      const reasonText = $('#mv_return_reason option:selected').text();
      const fullNote = `RETOUR FOURNISSEUR - ${reasonText}${note ? ': ' + note : ''}`;

      const data = {
        produit: produit,
        quantite: quantite,
        fournisseur: fournisseur,
        warehouse: warehouse,
        reason: reason,
        note: fullNote,
        date: date
      };

      postJSON(apiBase + '/mouvements/return_supplier/', data)
        .then(function(){
          notify('success', 'Retour fournisseur enregistré avec succès');
          // Réinitialiser le formulaire
          $('#mv_return_produit').val('');
          $('#mv_return_qty').val('');
          $('#mv_return_fournisseur').val('');
          $('#mv_return_reason').val('');
          $('#mv_return_note').val('');
          $('#mv_return_date').val(today);
          reloadJournal();
        })
        .catch(function(xhr){
          const msg = (xhr && xhr.responseJSON && (xhr.responseJSON.detail || xhr.responseJSON.error)) || 'Erreur lors de l\'enregistrement du retour';
          notify('error', msg);
        });
    });
  }

  function setupPrintRetour(){
    // Event listener pour les boutons d'impression (délégation d'événement)
    $(document).off('click.mouvements', '.btn-print-retour').on('click.mouvements', '.btn-print-retour', function(){
      const $btn = $(this);

      // Récupérer les données depuis les attributs data-*
      const date = $btn.data('date');
      const produit = $btn.data('produit');
      const quantite = $btn.data('quantite');
      const entrepot = $btn.data('entrepot');
      const ref = $btn.data('ref');
      const note = $btn.data('note') || '';

      // Extraire le motif et les notes depuis la note complète
      // Format: "RETOUR FOURNISSEUR - [Motif]: [Notes]"
      let motif = '';
      let notes = note;
      let fournisseur = 'Non spécifié';

      if (note.includes('RETOUR FOURNISSEUR -')) {
        const parts = note.replace('RETOUR FOURNISSEUR - ', '').split(':');
        motif = parts[0].trim();
        notes = parts.length > 1 ? parts.slice(1).join(':').trim() : '';
      }

      // Remplir le modal
      $('#print_retour_date').text(date);
      $('#print_retour_ref').text(ref || 'N/A');
      $('#print_retour_produit').text(produit);
      $('#print_retour_quantite').text(quantite);
      $('#print_retour_fournisseur').text(fournisseur);
      $('#print_retour_entrepot').text(entrepot);
      $('#print_retour_motif').text(motif || 'Non spécifié');
      $('#print_retour_notes').text(notes || 'Aucune note');
      $('#print_generated_date').text(new Date().toLocaleString('fr-FR'));

      // Ouvrir le modal
      $('#modalImprimerRetour').modal('show');
    });
  }

  function init(){
    if (!$('#tmouv').length) return; // not on mouvements page
    if ($('#tmouv').data('mvInit')) return; // déjà initialisé pour cet affichage
    $('#tmouv').data('mvInit', true);
    // Ensure selects exist before loading
    Promise.all([
      loadProducts(['#mv_transfer_produit', '#mv_loss_produit', '#mv_outflow_produit', '#mv_return_produit']),
      loadWarehouses(['#mv_transfer_from', '#mv_transfer_to', '#mv_loss_warehouse', '#mv_outflow_warehouse', '#mv_return_warehouse', '#mv_wh']),
      loadFournisseurs(['#mv_return_fournisseur'])
    ]).then(reloadJournal);
    setupFilter();
    setupTransfer();
    setupLoss();
    setupOutflow();
    setupReturn();
    setupPrintRetour();
  }

  $(document).ready(init);
  // Réouverture de la page (script déjà chargé : redirect.js ne le ré-exécute pas) ; avant, les
  // listes (produits, dépôts) restaient vides quand on revenait sur Mouvements
  document.addEventListener('fragment:loaded', function(){ init(); });
})();
