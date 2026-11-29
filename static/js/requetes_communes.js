/**
 * Lectures en double : une seule requête au serveur.
 *
 * Beaucoup d'écrans lancent la même lecture deux fois en même temps à l'ouverture (plusieurs
 * déclencheurs d'initialisation). Si une lecture GET identique (même adresse) est DÉJÀ EN COURS,
 * la seconde reçoit la même réponse au lieu de retélécharger.
 *
 * - Aucun cache : dès que la requête est terminée, la suivante repart au serveur.
 * - Toute écriture (POST, PUT, PATCH, DELETE) oublie les lectures en cours : une liste rechargée
 *   après un enregistrement ne reçoit jamais une réponse d'avant l'enregistrement.
 * - Concerne window.fetch et jQuery ($.ajax, $.get, $.getJSON).
 */
(function () {
    'use strict';

    const enCours = new Map();   // clé -> promesse (fetch) ou jqXHR (jQuery)
    const oublier = function () { enCours.clear(); };

    function methodeDe(input, init) {
        return String((init && init.method) || (input && typeof input === 'object' && input.method) || 'GET').toUpperCase();
    }

    // ── fetch ────────────────────────────────────────────────────────────────
    const fetchPrecedent = window.fetch;
    window.fetch = function (input, init) {
        const methode = methodeDe(input, init);
        if (methode !== 'GET' && methode !== 'HEAD') {
            oublier();
            return fetchPrecedent.apply(this, arguments);
        }
        const url = (typeof input === 'string') ? input : (input && input.url);
        if (!url || (init && init.signal)) return fetchPrecedent.apply(this, arguments);
        const cle = 'F ' + methode + ' ' + url;
        let base = enCours.get(cle);
        if (!base) {
            base = fetchPrecedent.apply(this, arguments);
            enCours.set(cle, base);
            const fin = function () { if (enCours.get(cle) === base) enCours.delete(cle); };
            base.then(fin, fin);
        }
        // Chaque appelant lit sa propre copie du corps de la réponse
        return base.then(function (r) { return r.clone(); });
    };

    // ── jQuery ───────────────────────────────────────────────────────────────
    function brancherJQuery() {
        const $ = window.jQuery;
        if (!$ || !$.ajax || $.ajax.__requetesCommunes) return;
        const ajaxPrecedent = $.ajax;
        const nouveau = function (url, options) {
            let reglages = options;
            if (typeof url === 'object') { reglages = url; url = undefined; }
            reglages = reglages || {};
            const adresse = url || reglages.url || '';
            const methode = String(reglages.method || reglages.type || 'GET').toUpperCase();
            if (methode !== 'GET') {
                oublier();
                return ajaxPrecedent.apply(this, arguments);
            }
            if (!adresse || reglages.async === false || reglages.beforeSend || reglages.xhr) {
                return ajaxPrecedent.apply(this, arguments);
            }
            let donnees = reglages.data;
            if (donnees && typeof donnees === 'object') { try { donnees = $.param(donnees); } catch (e) { donnees = String(donnees); } }
            const cle = 'J ' + adresse + ' ' + (donnees || '') + ' ' + (reglages.dataType || '');
            const existant = enCours.get(cle);
            if (existant) {
                // Mêmes rappels que si la requête avait été faite : success / error / complete
                const ctx = reglages.context || reglages;
                if (reglages.success) existant.done(function () { const a = arguments; [].concat(reglages.success).forEach(function (f) { f && f.apply(ctx, a); }); });
                if (reglages.error) existant.fail(function () { const a = arguments; [].concat(reglages.error).forEach(function (f) { f && f.apply(ctx, a); }); });
                if (reglages.complete) existant.always(function () { const a = arguments; [].concat(reglages.complete).forEach(function (f) { f && f.apply(ctx, a); }); });
                return existant;
            }
            const jqxhr = ajaxPrecedent.apply(this, arguments);
            if (jqxhr && jqxhr.always) {
                enCours.set(cle, jqxhr);
                jqxhr.always(function () { if (enCours.get(cle) === jqxhr) enCours.delete(cle); });
            }
            return jqxhr;
        };
        nouveau.__requetesCommunes = true;
        $.ajax = nouveau;
    }
    brancherJQuery();
    document.addEventListener('DOMContentLoaded', brancherJQuery);
})();
