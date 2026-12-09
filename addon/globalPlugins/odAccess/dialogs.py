"""Keyboard-accessible wx dialogs for NVDA."""

import os
import threading
from datetime import datetime
from pathlib import Path

import addonHandler
import languageHandler
import ui
import wx
from logHandler import log

from .api import APIError, ConnectionError, Credentials, ORDER_PAGE, REQUIREMENTS_PAGE, ServiceError, token_url
from .domains import DEFAULT_EXTENSIONS, REGIONS, Domains, connect, display_name, names_for, years


addonHandler.initTranslation()


def _show_link(target):
    try:
        os.startfile(str(target))
    except OSError:
        ui.message(_("Windows could not open this link."))


def _help():
    directory = Path(__file__).parents[2] / "doc"
    locale = languageHandler.getLanguage().replace("-", "_")
    for language in (locale, locale.split("_")[0], "en"):
        page = directory / language / "readme.html"
        if page.is_file():
            _show_link(page)
            return


def _error_text(error):
    if isinstance(error, ConnectionError):
        return _("Could not connect to OVHcloud. Check your connection and try again.")
    if isinstance(error, APIError):
        if error.status in (401, 403):
            return _("OVHcloud refused access. Check the API keys and their permissions in Account.")
        if error.status == 429:
            return _("OVHcloud is receiving too many requests. Wait a moment and try again.")
        message = _("OVHcloud returned error {code}.").format(code=error.status)
        return message + ("\n\n" + error.detail if error.detail else "")
    if isinstance(error, ServiceError):
        messages = {
            "connect_first": _("Connect your OVHcloud account first."),
            "invalid_name": _("Enter a valid domain name or a single name without its ending."),
            "need_extensions": _("Enter at least one domain ending."),
            "need_keys": _("Enter all three API keys."),
            "invalid_keys": _("API keys must contain only letters and digits."),
            "unsupported_region": _("This account uses an OVHcloud region outside this add-on’s European API."),
            "storage": _("OD Access could not read or save its encrypted data in the NVDA configuration folder."),
            "offer_changed": _("The offer changed. Search again to get the current offer."),
            "quote_changed": _("OVHcloud changed the price or terms. Prepare the order again to review the changes."),
            "payment_changed": _("The default payment method changed. Prepare the order again."),
            "existing_order": _("An order for this domain is already in your order list. Check its status there."),
            "checkout_uncertain": _("OVHcloud did not confirm the response. Open Orders and check the status before trying again."),
            "need_consent": _("Confirm the terms and consent to immediate processing before placing the order."),
            "required_field": _("Complete this required field: {detail}"),
            "invalid_contact": _("Enter a valid numeric contact ID from OVHcloud."),
            "invalid_json": _("Enter valid JSON for this field: {detail}"),
            "no_match": _("OVHcloud has not returned a unique matching order. Check your orders on the OVHcloud website."),
            "missing_order": _("This order is no longer in the local list."),
            "unexpected_reply": _("OVHcloud returned an incomplete response. Try again."),
        }
        message = messages.get(error.reason, _("OD Access could not complete this action."))
        message = message.format(detail=error.detail)
        if error.reason == "checkout_uncertain" and error.detail:
            message += "\n\n" + error.detail
        return message
    return _("OD Access could not complete this action.")


class Dialog(wx.Dialog):
    def __init__(self, parent, title, *, busy_label=None):
        style = wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
        super().__init__(parent, title=title, style=style)
        self.panel = wx.Panel(self)
        self.body = wx.BoxSizer(wx.VERTICAL)
        self.panel.SetSizer(self.body)
        self.outer = wx.BoxSizer(wx.VERTICAL)
        self.outer.Add(self.panel, 1, wx.EXPAND | wx.ALL, self.FromDIP(12))
        self.SetSizer(self.outer)
        self.gap = self.FromDIP(7)
        screen = wx.GetClientDisplayRect()
        self.width = min(self.FromDIP(640), max(self.FromDIP(300), screen.width - self.FromDIP(70)))
        self._tasks = []
        self._busy = False
        self._alive = True
        self._child = None
        self._busy_label = busy_label or _("Contacting OVHcloud…")
        self.status = None
        self.Bind(wx.EVT_CLOSE, self._close)

    def _static(self, text):
        widget = wx.StaticText(self.panel, label=text)
        widget.Wrap(self.width)
        self.body.Add(widget, 0, wx.EXPAND | wx.BOTTOM, self.gap)
        return widget

    def _text(self, label, value="", style=0, lines=1):
        legend = wx.StaticText(self.panel, label=label)
        widget = wx.TextCtrl(self.panel, value=value, style=style, name=label)
        self.body.Add(legend, 0, wx.BOTTOM, self.FromDIP(3))
        self.body.Add(widget, int(lines > 1), wx.EXPAND | wx.BOTTOM, self.gap)
        if lines > 1:
            widget.SetMinSize((-1, self.FromDIP(20 * lines)))
        if not style & wx.TE_READONLY:
            self._tasks.append(widget)
        return widget

    def _list(self, label, height=116):
        # Create the visible label before the standard list box for MSAA.
        legend = wx.StaticText(self.panel, label=label)
        widget = wx.ListBox(self.panel, name=label)
        widget.SetMinSize((self.width, self.FromDIP(height)))
        self.body.Add(legend, 0, wx.BOTTOM, self.FromDIP(3))
        self.body.Add(widget, 1, wx.EXPAND | wx.BOTTOM, self.gap)
        self._tasks.append(widget)
        return widget

    def _check(self, label):
        field = wx.CheckBox(self.panel, label=label)
        self.body.Add(field, 0, wx.BOTTOM, self.gap)
        self._tasks.append(field)
        return field

    def _row(self):
        row = wx.WrapSizer(wx.HORIZONTAL)
        self.body.Add(row, 0, wx.EXPAND | wx.TOP, self.gap)
        return row

    def _button(self, row, label, action, id=wx.ID_ANY):
        button = wx.Button(self.panel, id=id, label=label)
        button.Bind(wx.EVT_BUTTON, lambda event: action())
        row.Add(button, 0, wx.RIGHT | wx.BOTTOM, self.gap)
        self._tasks.append(button)
        return button

    def _status_line(self):
        self.status = self._static(" ")

    def _set_status(self, message, *, speak=True):
        if self.status:
            self.status.SetLabel(message)
            self.status.Wrap(self.width)
            self.Layout()
        if speak and message.strip():
            ui.message(message)

    def _finish_layout(self):
        self.panel.SetMinSize((self.width, -1))
        self.outer.SetSizeHints(self)
        self.Fit()
        self.CentreOnParent()

    def _message(self, message, style=wx.OK | wx.ICON_INFORMATION):
        with wx.MessageDialog(self, message, self.GetTitle(), style) as dialog:
            return dialog.ShowModal()

    def _error(self, error):
        if not isinstance(error, (APIError, ConnectionError, ServiceError)):
            log.error("OD Access dialog error: %s", type(error).__name__)
        self._message(_error_text(error), wx.OK | wx.ICON_ERROR)

    def _run(self, task, success, *, failed=None):
        if self._busy:
            return
        self._busy = True
        self._set_status(self._busy_label)
        # Keep the currently focused native control enabled so keyboard focus
        # stays in the dialog while the request runs.
        focused = wx.Window.FindFocus()
        enabled = [widget for widget in self._tasks if widget.IsEnabled() and widget is not focused]
        for widget in enabled:
            widget.Disable()

        def finish(result, error):
            if not self._alive:
                return
            self._busy = False
            for widget in enabled:
                widget.Enable()
            self._set_status(" ", speak=False)
            if error is None:
                success(result)
            else:
                self._error(error)
                if failed:
                    failed(error)

        def worker():
            try:
                result = task()
            except Exception as error:
                wx.CallAfter(finish, None, error)
            else:
                wx.CallAfter(finish, result, None)

        threading.Thread(target=worker, name="OD Access request", daemon=True).start()

    def _show_modal(self, dialog):
        self._child = dialog
        try:
            return dialog.ShowModal()
        finally:
            self._child = None
            if dialog:
                dialog.force_close()

    def _cancel(self):
        if not self._busy:
            if self.IsModal():
                self.EndModal(wx.ID_CANCEL)
            else:
                self.Close()

    def _close(self, event):
        if self._busy and event.CanVeto():
            event.Veto()
            return
        if self.IsModal():
            self.EndModal(wx.ID_CANCEL)
        else:
            self.force_close()

    def force_close(self):
        if not self._alive:
            return
        self._alive = False
        if self._child:
            self._child.force_close()
        if self.IsModal():
            self.EndModal(wx.ID_CANCEL)
        self.Destroy()


class AccountDialog(Dialog):
    def __init__(self, parent, store, state):
        super().__init__(parent, _("OVHcloud account"))
        self.store = store
        self.state = state
        account = state["account"]
        if account:
            self._static(_("Connected as {account}.").format(account=account["id"]))
        self._static(_("Create API keys on OVHcloud, then paste the three values here."))
        self._button(self._row(), _("Open OVHcloud key creation"), lambda: _show_link(token_url()))
        self.application = self._text(_("Application key"))
        self.secret = self._text(_("Application secret"), style=wx.TE_PASSWORD)
        self.consumer = self._text(_("Consumer key"), style=wx.TE_PASSWORD)
        region_label = _("Country for public prices")
        region_name = wx.StaticText(self.panel, label=region_label)
        self.region = wx.Choice(self.panel, choices=REGIONS, name=region_label)
        self.body.Add(region_name, 0, wx.BOTTOM, self.FromDIP(3))
        self.body.Add(self.region, 0, wx.EXPAND | wx.BOTTOM, self.gap)
        self._tasks.append(self.region)
        self.region.SetStringSelection(state["region"] if state["region"] in REGIONS else "PL")
        self._status_line()
        row = self._row()
        self._button(row, _("Save"), self._save, wx.ID_OK).SetDefault()
        if account:
            self._button(row, _("Disconnect account"), self._disconnect)
        self._button(row, _("Cancel"), self._cancel, wx.ID_CANCEL)
        self._finish_layout()
        self.application.SetFocus()

    def _save(self):
        keys = [field.GetValue().strip() for field in (self.application, self.secret, self.consumer)]
        region = self.region.GetStringSelection()
        if not any(keys):
            self._save_local(self.state["account"], region)
            return
        self._run(
            lambda: connect(Credentials(*keys), region),
            lambda account: self._save_local(account, region),
        )

    def _disconnect(self):
        self._save_local(None, self.region.GetStringSelection())

    def _save_local(self, account, region):
        if self._busy:
            return
        try:
            self.store.save_account(account, region)
        except ServiceError as error:
            self._error(error)
        else:
            self.EndModal(wx.ID_OK)


class RequirementsDialog(Dialog):
    def __init__(self, parent, draft, account):
        super().__init__(parent, _("Registration details"))
        self.values = {}
        self._fields = {}
        domain = display_name(draft.offer.domain)
        self._static(_("Domain: {domain}").format(domain=domain))
        self._static(_("Holder details default to {holder}.").format(holder=account["name"]))
        self._button(self._row(), _("Open OVHcloud domain requirements"), lambda: _show_link(REQUIREMENTS_PAGE))
        scroll = wx.ScrolledWindow(self.panel, style=wx.TAB_TRAVERSAL | wx.VSCROLL)
        fields = wx.BoxSizer(wx.VERTICAL)
        scroll.SetSizer(fields)
        scroll.SetScrollRate(0, self.FromDIP(10))
        self.body.Add(scroll, 1, wx.EXPAND | wx.BOTTOM, self.gap)
        labels = {
            "OWNER_CONTACT": _("Holder contact ID (optional)"),
            "ADMIN_ACCOUNT": _("Administrative contact account (optional)"),
            "TECH_ACCOUNT": _("Technical contact account (optional)"),
            "DNS": _("Name servers, separated by semicolons (optional)"),
            "OWNER_LEGAL_AGE": _("I confirm the holder meets the minimum age."),
            "ACCEPT_CONDITIONS": _("I accept the registry’s special conditions."),
        }
        for requirement in draft.requirements:
            label = labels.get(requirement.label, requirement.label)
            checked = requirement.kind in ("boolean", "bool") or requirement.label in (
                "OWNER_LEGAL_AGE", "ACCEPT_CONDITIONS",
            )
            if checked:
                field = wx.CheckBox(scroll, label=label)
            else:
                legend = wx.StaticText(scroll, label=label)
                fields.Add(legend, 0, wx.BOTTOM, self.FromDIP(3))
                field = wx.TextCtrl(scroll, name=label)
            fields.Add(field, 0, wx.EXPAND | wx.BOTTOM, self.gap)
            self._fields[requirement.label] = requirement, field, checked
            self._tasks.append(field)
        scroll.FitInside()
        scroll.SetMinSize((self.width, min(fields.GetMinSize().height, self.FromDIP(250))))
        row = self._row()
        self._button(row, _("Review order"), self._accept, wx.ID_OK).SetDefault()
        self._button(row, _("Cancel"), self._cancel, wx.ID_CANCEL)
        self._finish_layout()
        if self._fields:
            next(iter(self._fields.values()))[1].SetFocus()

    def _accept(self):
        for label, (requirement, field, checked) in self._fields.items():
            if checked:
                value = "true" if field.GetValue() else ""
            else:
                value = field.GetValue().strip()
            if requirement.required and not value:
                self._error(ServiceError("required_field", field.GetLabel() if checked else field.GetName()))
                field.SetFocus()
                return
            self.values[label] = value
        self.EndModal(wx.ID_OK)


class ReviewDialog(Dialog):
    def __init__(self, parent, service, review):
        super().__init__(parent, _("Confirm order"))
        self.review = review
        self.service = service
        self.entry = None
        draft = review.draft
        facts = [
            _("Domain: {domain}").format(domain=display_name(draft.offer.domain)),
            _("Holder: {holder}").format(holder=review.holder),
            _("Registration period in years: {years}").format(years=years(draft.duration)),
            _("Total including tax: {price}").format(price=review.total_text),
        ]
        if draft.offer.renewal:
            facts.append(_("Current renewal price: {price}").format(price=draft.offer.renewal))
        self.summary = self._text(_("Order summary"), "\n".join(facts), wx.TE_MULTILINE | wx.TE_READONLY, len(facts) + 1)
        self.terms = self._list(_("Order terms"), height=68)
        self.terms.Set([term.name or _("OVHcloud terms") for term in review.contracts])
        self.open_terms = self._button(self._row(), _("Read selected terms"), self._terms)
        if review.contracts:
            self.terms.SetSelection(0)
        else:
            self.open_terms.Disable()
        self.terms.Bind(wx.EVT_LISTBOX_DCLICK, lambda event: self._terms())
        self.accept = self._check(_("I accept the terms of this order."))
        self.waiver = self._check(_("I request immediate processing and waive my right of withdrawal."))
        method = review.default_payment
        if method:
            self._static(_("Default payment method: {method}").format(method=method[1]))
        self.pay = self._check(_("Pay now using the default saved method."))
        self.pay.Enable(bool(method))
        self._status_line()
        row = self._row()
        self._button(row, _("Place order"), self._submit)
        self._button(row, _("Cancel"), self._cancel, wx.ID_CANCEL).SetDefault()
        self._finish_layout()
        self.summary.SetFocus()

    def _terms(self):
        if self._busy:
            return
        index = self.terms.GetSelection()
        if index == wx.NOT_FOUND:
            return
        term = self.review.contracts[index]
        if term.url:
            _show_link(term.url)
        elif term.content:
            ui.browseableMessage(term.content, term.name or _("OVHcloud terms"))

    def _submit(self):
        if self._busy:
            return
        waive, accept = self.waiver.GetValue(), self.accept.GetValue()
        if not waive or not accept:
            self._error(ServiceError("need_consent"))
            (self.accept if not accept else self.waiver).SetFocus()
            return
        auto_pay = self.pay.IsEnabled() and self.pay.GetValue()
        self._run(
            lambda: self.service.submit(self.review, auto_pay, waive, accept),
            self._submitted, failed=self._submit_failed,
        )

    def _submitted(self, entry):
        self.entry = entry
        self.EndModal(wx.ID_OK)

    def _submit_failed(self, error):
        if isinstance(error, ServiceError) and error.reason in (
            "quote_changed", "payment_changed", "checkout_uncertain", "existing_order",
        ):
            self.EndModal(wx.ID_CANCEL)


def _order_status(status):
    labels = {
        "pending": _("Checkout response missing"),
        "submitted": _("Order placed"),
        "cancelled": _("Cancelled"),
        "cancelling": _("Cancelling"),
        "checking": _("OVHcloud is checking the order"),
        "delivered": _("Delivered"),
        "delivering": _("Being delivered"),
        "documentsRequested": _("Documents requested"),
        "notPaid": _("Awaiting payment"),
        "unknown": _("Status unknown"),
    }
    return labels.get(status, labels["unknown"])


class OrdersDialog(Dialog):
    def __init__(self, parent, service, selected):
        super().__init__(parent, _("OVHcloud orders"))
        self.service = service
        self.entries = []
        self.orders = self._list(_("Orders placed with OD Access"), height=150)
        self.orders.Bind(wx.EVT_LISTBOX, lambda event: self._buttons())
        self.orders.Bind(wx.EVT_LISTBOX_DCLICK, lambda event: self._refresh())
        self._status_line()
        row = self._row()
        self.refresh = self._button(row, _("Check order status"), self._refresh)
        self.payment = self._button(row, _("Open selected order"), self._open)
        row = self._row()
        self._button(row, _("Open OVHcloud order history"), lambda: _show_link(ORDER_PAGE))
        self.clear = self._button(row, _("Clear unresolved entry"), self._clear)
        self._button(row, _("Close"), self._cancel, wx.ID_CANCEL).SetDefault()
        self._load(selected)
        self._finish_layout()
        self.orders.SetFocus()

    def _load(self, selected):
        try:
            state = self.service.store.read()
        except ServiceError as error:
            self._error(error)
            return
        self.entries = [entry for entry in state["orders"] if entry["account"] == self.service.account["id"]]
        self.orders.Set([self._row_text(entry) for entry in self.entries])
        if self.entries:
            index = next((i for i, entry in enumerate(self.entries) if entry["cart_id"] == selected), 0)
            self.orders.SetSelection(index)
        self._buttons()

    def _row_text(self, entry):
        identity = str(entry["order_id"] or datetime.fromtimestamp(entry["timestamp"]).strftime("%Y-%m-%d %H:%M"))
        return "{domain}, {price}, {status}, {identity}".format(
            domain=display_name(entry["domain"]), price=entry["amount_text"],
            status=_order_status(entry["status"]), identity=identity,
        )

    def _selected(self):
        index = self.orders.GetSelection()
        return self.entries[index] if index != wx.NOT_FOUND else None

    def _buttons(self):
        if self._busy:
            return
        entry = self._selected()
        self.refresh.Enable(entry is not None)
        self.payment.Enable(bool(entry and entry["order_id"]))
        self.clear.Enable(bool(entry and entry["order_id"] is None))

    def _refresh(self):
        entry = self._selected()
        if entry and not self._busy:
            self._run(lambda: self.service.refresh_order(entry), self._updated)

    def _updated(self, entry):
        self._load(entry["cart_id"])
        self._set_status(self._row_text(entry))
        self.orders.SetFocus()

    def _open(self):
        entry = self._selected()
        if entry and not self._busy:
            _show_link(entry["url"] or ORDER_PAGE)

    def _clear(self):
        entry = self._selected()
        if self._busy or not entry or entry["order_id"] is not None:
            return
        message = _("Clear this entry after checking that OVHcloud did not create an order for this domain.")
        if self._message(message, wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION) == wx.ID_YES:
            try:
                self.service.store.remove_unconfirmed_order(entry["cart_id"])
            except ServiceError as error:
                self._error(error)
            else:
                self._load(None)


class DomainsDialog(Dialog):
    def __init__(self, parent, store, closed):
        super().__init__(parent, _("OD Access for OVHcloud"))
        self.store = store
        self._closed = closed
        self.state = {"account": None, "region": "PL"}
        self.results = []
        self.account_status = self._static(" ")
        self.name = self._text(_("Domain name"), style=wx.TE_PROCESS_ENTER)
        self.name.Bind(wx.EVT_TEXT_ENTER, lambda event: self._search())
        self.extensions = self._text(_("Domain endings, separated by commas"), DEFAULT_EXTENSIONS)
        row = self._row()
        self._button(row, _("Search"), self._search).SetDefault()
        self._button(row, _("Suggest similar names"), self._suggest)
        self.results_box = self._list(_("Search results"))
        self.results_box.Bind(wx.EVT_LISTBOX, lambda event: self._result_buttons())
        self.results_box.Bind(wx.EVT_LISTBOX_DCLICK, lambda event: self._activate())
        self.results_box.Bind(wx.EVT_KEY_DOWN, self._result_key)
        row = self._row()
        self.check_selected = self._button(row, _("Check selected name"), self._check_selected)
        self.prepare = self._button(row, _("Prepare order"), self._activate)
        self._status_line()
        row = self._row()
        self._button(row, _("Account"), self._account)
        self.orders = self._button(row, _("Orders"), self._orders)
        self._button(row, _("Help"), _help, wx.ID_HELP)
        self._button(row, _("Close"), self._cancel, wx.ID_CANCEL)
        self._load_account()
        self._result_buttons()
        self._finish_layout()

    def _load_account(self):
        try:
            self.state = self.store.read()
        except ServiceError as error:
            self._set_status(_error_text(error))
        account = self.state["account"]
        label = _("Connected as {account}.").format(account=account["id"]) if account else _(
            "Connect an account to check exact availability and place orders.",
        )
        self.account_status.SetLabel(label)
        self.account_status.Wrap(self.width)
        self.orders.Enable(bool(account))
        self.Layout()

    def _service(self):
        return Domains(self.state["account"], self.state["region"], self.store)

    def _read_query(self):
        try:
            return names_for(self.name.GetValue(), self.extensions.GetValue())
        except ServiceError as error:
            self._error(error)
            (self.extensions if error.reason == "need_extensions" else self.name).SetFocus()
            return []

    def _search(self):
        if self._busy:
            return
        query = self._read_query()
        if query:
            service = self._service()
            self._run(lambda: service.search(query), self._show_results)

    def _suggest(self):
        if self._busy:
            return
        query = self._read_query()
        if query:
            service = self._service()
            self._run(lambda: service.suggestions(query[0]), self._show_results)

    def _row_text(self, offer):
        labels = {
            "available": _("Available for registration"),
            "premium": _("Available, premium price"),
            "unavailable": _("Unavailable for registration"),
            "catalogue": _("Catalogue prices, availability unchecked"),
            "catalogue_missing": _("Ending absent from public catalogue"),
            "suggestion": _("Suggested name"),
            "lookup_failed": _("Could not check availability"),
        }
        items = [display_name(offer.domain), labels[offer.status]]
        if offer.registration:
            items.append(_("Registration: {price}").format(price=offer.registration))
        if offer.renewal:
            items.append(_("Renewal: {price}").format(price=offer.renewal))
        return ", ".join(items)

    def _show_results(self, results):
        self.results = results
        self.results_box.Set([self._row_text(offer) for offer in results])
        if not results:
            self._set_status(_("No results."))
        else:
            self.results_box.SetSelection(0)
            self._set_status(_("Results: {count}").format(count=len(results)), speak=False)
            self.results_box.SetFocus()
        self._result_buttons()

    def _selected(self):
        index = self.results_box.GetSelection()
        return self.results[index] if index != wx.NOT_FOUND else None

    def _result_buttons(self):
        if self._busy:
            return
        offer = self._selected()
        self.prepare.Enable(bool(offer and offer.durations))
        self.check_selected.Enable(bool(offer and offer.status in ("suggestion", "lookup_failed")))

    def _result_key(self, event):
        if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._activate()
        else:
            event.Skip()

    def _check_selected(self):
        offer = self._selected()
        if offer and not self._busy:
            self.name.SetValue(display_name(offer.domain))
            self._search()

    def _activate(self):
        offer = self._selected()
        if self._busy or not offer:
            return
        if offer.durations:
            self._prepare_order(offer)
        elif offer.issue:
            self._error(offer.issue)
        elif offer.status == "suggestion":
            self._check_selected()

    def _prepare_order(self, offer):
        service = self._service()
        if len(offer.durations) == 1:
            duration = offer.durations[0]
        else:
            with wx.SingleChoiceDialog(
                self, _("Choose the registration period in years."), _("Registration period"),
                [str(years(option)) for option in offer.durations],
            ) as dialog:
                dialog.SetSelection(0)
                if dialog.ShowModal() != wx.ID_OK:
                    return
                duration = offer.durations[dialog.GetSelection()]
        self._run(lambda: service.prepare(offer, duration), lambda draft: self._requirements(service, draft))

    def _requirements(self, service, draft):
        values = {}
        if draft.requirements:
            dialog = RequirementsDialog(self, draft, service.account)
            if self._show_modal(dialog) != wx.ID_OK:
                return
            values = dialog.values
        self._run(lambda: service.review(draft, values), lambda review: self._review(service, review))

    def _review(self, service, review):
        dialog = ReviewDialog(self, service, review)
        if self._show_modal(dialog) != wx.ID_OK:
            return
        entry = dialog.entry
        self._set_status(_("Order {number} was placed.").format(number=entry["order_id"]))
        if not entry["auto_pay"] and entry["url"]:
            _show_link(entry["url"])
        else:
            self._orders(entry["cart_id"])

    def _account(self):
        if self._busy:
            return
        dialog = AccountDialog(self, self.store, self.state)
        if self._show_modal(dialog) == wx.ID_OK:
            self._load_account()
            self._show_results([])
            self._set_status(" ", speak=False)
            self.name.SetFocus()

    def _orders(self, selected=None):
        if self.state["account"] and not self._busy:
            self._show_modal(OrdersDialog(self, self._service(), selected))

    def force_close(self):
        super().force_close()
        self._closed()
