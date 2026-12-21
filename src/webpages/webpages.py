#!/usr/bin/env python3

"""Web front-end for the storage management system."""

import datetime
from io import BytesIO
import json
import os
import re
import requests

from flask import Flask, request, redirect, Response
# from flask_cors import CORS

from barcode import EAN13
from barcode.writer import SVGWriter

from expressionive.expressionive import htmltags as T
from expressionive import exprpages
from expressionive.expridioms import switchable_panel, wrap_box

import web_auth
import barcode_lookup

# TODO: should we get these dynamically?
# Where this server finds the API server, and the address at which
# browsers reach this server.  Overridden by environment variables
# when running in containers (see docker-compose.yaml).
API = os.environ.get("STORAGE_API_URL", "http://127.0.0.1:8000")
WEB = os.environ.get("STORAGE_WEB_URL", "http://127.0.0.1:5000")

app = Flask("storage")

# Login via Keycloak; anonymous visitors can look but not change anything.
web_auth.init_app(app, WEB)

NETWORK_TIMEOUT = None

LOGO_URL = "https://makespace.github.io/Branding/assets/Logos/makespace_logo.svg"
FIELDS_REFERENCE = "https://github.com/hillwithsmallfields/makespace_storage/blob/trunk/doc/fields.md#"

# CORS(app, origins=[WEB+"/*", API+"/*"])

# CORS(app, origins=["*"])

def login_status():
    """Say who is logged in, with a link to log in or out."""
    user = web_auth.current_user()
    if user is None:
        return T.div(class_='login_status logged_out')[
            "Not logged in: you can look things up, but to make changes you must ",
            T.a(href="/login?next=" + requests.utils.quote(request.full_path.rstrip('?'), safe=''))["log in"],
            "."]
    membership = user.get('membership_number')
    return T.div(class_='login_status logged_in')[
        "Logged in as ", T.span(class_='username')[user.get('name') or user['username']],
        f" ({user.get('level') or 'no storage access'}",
        f", membership number {membership})" if membership else ")",
        " [", T.a(href="/logout")["Log out"], "]"]

def logged_in():
    """Return whether the current user is logged in."""
    return web_auth.current_user() is not None

def am_admin():
    """Return whether the current user is logged in as an admin."""
    return logged_in() and web_auth.current_user()['level'] == 'admin'

_field_descriptions = None

def field_description(form_type, field_name):
    """Return the field description for the given form type and field name."""
    global _field_descriptions
    if _field_descriptions is None:
        _field_descriptions = get_json("/field_descriptions")
    return _field_descriptions[form_type].get(field_name)

def suggested_fields(form_type):
    """Return the suggested field names for the given type of form."""
    global _field_descriptions
    if _field_descriptions is None:
        _field_descriptions = get_json("/field_descriptions")
    return _field_descriptions[form_type].keys()

def field_is_hidden(field_name):
    """Return whether a field should be hidden."""
    return (field_name.endswith("_URL")
            or field_name in ('referring_page'))

def top_heading(text, **kwargs):
    """Return the top heading for a page."""
    return T.h1(**kwargs)[
        T.a(href="https://web.makespace.org/")[T.img(height="25", src=LOGO_URL)],
        T.span(class_='boxed')[T.a(href="/")[T.img(height="25", src=LOGO_URL)]],
        text]

def quick_form(current_item=None,
               previous_destination=None,
               focus_mover=False,
               item_page=False,
               stock_page=False):
    """Return the quick access search form that goes at the top of each page."""

    def autofocus(yes):
        return {'autofocus': True} if yes else {}

    return T.div(class_='quick_form')[
        login_status(),
        T.div(class_='finder')[
            T.form(action="/", method='get')[
                T.fieldset[
                    T.legend["Item finder"],
                    T.label(for_="item")["Name or barcode"],
                    T.input(type="text", name="item", id="item_to_find", **autofocus(not focus_mover)),
                    T.button(type='submit')["Find item"]]]],
            (T.div(class_='mover')[
                T.form(action="/move" if item_page else "/update_stock",
                       method='post')[
                T.fieldset[
                    T.legend["Item mover"],
                    T.label(for_="destination")["Destination"
                                                + (f" (default {previous_destination})"
                                               if previous_destination
                                               else "")],
                    T.input(type='text', name='destination', id='destination', **autofocus(focus_mover)),
                    [T.label(for_='quantity')["Quantity"],
                     T.input(type='text', name='quantity', value="1"),
                     T.input(type='hidden', name='adjustment', value='+')] if stock_page else [],
                    T.input(type='hidden', name='current_item', value=current_item or ''),
                    T.input(type='hidden', name='default_destination', value=previous_destination or ""),
                    T.button(type='submit')["Move item"]]]]
             if (logged_in()
                 and (item_page or stock_page)
                 and current_item
                 and ((not is_fixed(current_item))
                      or am_admin()))
             else None)]

def header(**header_params):
    """Return the structure for our standard page header."""
    return [quick_form(**header_params)]

def footer():
    """Return the structure for our standard page footer."""
    return [T.hr(),
            T.p["[", T.a(href=WEB)["Assets home"], "][",
                T.a(href="https://web.makespace.org/")["Makespace"], "][",
                T.a(href="https://sites.google.com/makespace.org/equipment/home")["Equipment"], "][",
                T.a(href="https://web.makespace.org/training/")["Training"], "]"],
            T.p["Generated at ", datetime.datetime.now().isoformat(timespec='seconds')]]

def titled_page(title, page, body_params=None, header_params=None):
    """Add a title to an expressionive page body, convert it to text, and return that."""
    return str(exprpages.page_text(T.body(**(body_params or {}))[header(**(header_params or {})),
                                                                 page,
                                                                 footer()],
                                   title=title,
                                   script_text=get_script(),
                                   style_text=get_style()))

def get_script():
    """Read and return the script file to include inline."""
    with open("static/storage_manager.js") as instream:
        return instream.read()

def get_style():
    """Read and return the stylesheet to include inline."""
    with open("static/storage_manager.css") as instream:
        return instream.read()

def get_json(path, params=None):
    """Get JSON from the API server."""
    response = requests.get(f"{API}{path}", params=params or {}, headers=web_auth.api_headers(), timeout=NETWORK_TIMEOUT)
    if response.status_code == 200:
        return response.json()
    raise requests.exceptions.HTTPError(f"Could not get {path}: {response.status_code} with params {params}")

def post_json(path, params=None):
    """Post JSON to the API server."""
    response = requests.post(f"{API}{path}", json=params or {}, headers=web_auth.api_headers(), timeout=NETWORK_TIMEOUT)
    if response.status_code == 200:
        return response.json()
    raise requests.exceptions.HTTPError(
        f"Could not post {path}: {response.status_code} with params {params}; response is {response.content}")

def post_form(path, params=None):
    """Post JSON to the API server."""
    response = requests.post(f"{API}{path}", data=params or {}, headers=web_auth.api_headers(), timeout=NETWORK_TIMEOUT)
    if response.status_code == 200:
        return response.json()
    raise requests.exceptions.HTTPError(
        f"Could not post {path}: {response.status_code} with params {params}; response is {response.content}")

def get_attribute_with_provenance(item, attribute, local_only=False, default=None):
    """Get an attribute of an item from the API, as a tuple with the name of the defining type."""
    return get_json(f"/attribute/{item}/{attribute}",
                    params=({'local_only': True}
                            if local_only
                            else {})).get(attribute, default)

def get_attribute(item_name:str, attribute:str, local_only=False, default=None):
    """Get an attribute of an item from the API."""
    value, _provenance = get_attribute_with_provenance(item_name, attribute, local_only, default)
    return value

def get_attributes(item_name: str, fields: str):
    """Return the values and defining types for a collection of fields."""
    return get_json(f"/attributes/{item_name}/{';'.join(fields)}") if item_name else {}

def get_all_attributes(item_name):
    """Return the values and defining types for all defined fields."""
    return get_json(f"/all_attributes/{item_name}") if item_name else {}

def get_item_name(item):
    """Get the 'Name' attribute of an item.
    Useful for if you found the item from its barcode."""
    return get_attribute(item, 'Name', True) if item else "The world"

def is_fixed(item):
    """Return whether this item is fixed (i.e. its location should not be edited)."""
    return (att_dict := get_attribute(item, 'Fixed')) and att_dict['Fixed']

@app.route("/")
def home_page():
    """Return the top-level page for the site, if no search string was given.
    Otherwise, look up the search string and return the page for the result."""
    if (search_item := request.args.get('item')):
        return item_home(search_item)
    return titled_page(
        "Makespace asset tracker",
        T.div[top_heading("Makespace asset tracker home page"),
              T.div[T.h2["Top-level locations"],
                    T.ul[[T.li[T.span(class_="location")[T.a(href=f"/item/{site}")[site]]]
                          for site in get_json("/sites")['sites']]]],
              T.div[T.h2["Top-level types"],
                    T.ul[[T.li[T.span(class_="type")[T.a(href=f"/type/{tlt}")[tlt.title()]]]
                          for tlt in get_json("/top-level-types")['types']]]],
              T.div[T.h2["Stock types"],
                    T.ul[[T.li[T.span(class_="type")[T.a(href=f"/stock/{st}")[st.title()]]]
                          for st in get_json("/stock-types")['types']]]]])

@app.route("/move", methods=['post'])
def move():
    """Move an item to a new location."""
    current_item = request.form.get("current_item")
    destination = request.form.get("destination") or request.form.get("default_destination")
    r = post_form("/move", params={'item': current_item, 'location': destination, 'quantity': 1})
    if 'location_name' not in destination:
        return titled_page("Error",
                           T.p["location_name not specified in move parameters."])
    destination = r['location_name']
    return titled_page(
        "Move confirmation",
        [top_heading(f"Moved {current_item} to {destination}"),
         T.div(class_='move_confirmation')[
            top_heading("Move confirmation"),
            T.p[T.a(href=f"/item/{current_item}")[current_item],
                " is now at ",
                T.a(href=f"/item/{destination}")[destination]]]])

@app.route("/barcode/<number>")
def barcode_image(number):
    """Send back a barcode image for the requested number."""
    image = BytesIO()
    EAN13(str(number), writer=SVGWriter()).write(image)
    return Response(image.getvalue(), mimetype='image/svg+xml')

@app.route("/item/<item>")
def item_item(item):
    """Serve the home page for an item."""
    return item_home(item)

def summarise_one_location(location):
    """Summarise a location."""
    return [[T.span(class_="loc_layer")[
        f"{layer.get('Preposition', 'at')} ",
        T.a(href=f"/{layer['Name']}")[layer['Name']]]
             for layer in location]]

def summarise_location(location):
    """Summarise a location or collection of locations."""
    if not location:
        return "at large in the world"
    if isinstance(location[0], dict):
        return summarise_one_location(location)
    locs = []
    for loc in location:
        if locs:
            locs.append(" and ")
        locs.append(summarise_one_location(loc))
    return locs

def name_text(_form_type, name, hover=None):
    """Return the expressionive structure to display a name.

    A hover-text is attached if given.

    The text is linked to a reference page, which we hope will have the appropriate anchor.
    """

    def explain_specials(text):
        return ((text.removeprefix('*') + "  This field is used by the system.")
                if isinstance(text, str) and text.startswith('*')
                else text)

    def polite_form(name):
        text = name.replace('_', ' ')
        return T.a(href=FIELDS_REFERENCE + name.lower(), target='_blank')[text]

    return (polite_form(name)
            if not hover
            else T.span(class_='name')[polite_form(name),
                                       T.span(class_='explanation')[explain_specials(hover)]])

def supplies_value(_field_name, value, _item_dict):
    """Return a displayable form of a semicolon-separated list of supplies names."""
    return [T.a(href=f"/item/{si}")[si]
            for si in [s.strip() for s in value.split(';')]]

def location_value(_field_name, value, _item_dict):
    """Return a structure showing a location, with a link to view details of the location."""
    return T.a(href=f"/item/{value}")[value]

def type_value(_field_name, value, _item_dict):
    """Return a structure showing a type, with a link to view details of the type."""
    return T.a(href=f"/type/{value}")[value]

def date_value(field_name, value, item_dict):
    """Return a structure showing a date."""
    # For now, it's the same result as not having a display handler,
    return T.a(href=item_dict.get(field_name+"_URL"))[value]

def equipment_class_value(_field_name, value, _item_dict):
    """Return a structure showing the value of an equipment class."""
    return T.span(class_=f"{value}_equipment")[value]

def edit_supplies(field_name, value, _item_dict):
    """Return an editor for the supplies field."""
    # For now, it's the same result as not having an edit handler, but
    # I'd like it to put in multiple <select>s plus a way of adding
    # and deleting entries.  Or perhaps a list of checkboxes and a way
    # of adding things?
    return T.input(type='text',
                   name=field_name,
                   value=value)

def location_selector(field_name, item_type, old_location_name=None):
    """Return the expressionive structure for a selector for locations."""
    return (T.select(name=field_name, id=field_name)[
        [T.option(value=opt,
                  # I have to not supply 'selected' at all, as selected=False doesn't work
                  **({'selected': 'true'} if old_location_name==opt else {}))[opt]
         for opt in get_json(f"/locations_for/{item_type}")['locations']]])

def edit_location(field_name, value, item_dict):
    """Make an edit form part for the location of an item.
    Only the locations in which that type of item can be stored are presented."""
    name = item_dict.get('Name', "")
    # the types_data() collection should define that items of type 'any' can go in locations of type 'Location':
    item_type = item_dict.get('Type', 'any')
    old_location_name = get_item_name(value)
    return (T.a(href=f"{FIELDS_REFERENCE}#fixed", target='_blank')["This item is not movable"]
            if (name
                and is_fixed(field_name)
                and web_auth.current_user()['level'] != 'admin')
            else location_selector(field_name, item_type, old_location_name))

def type_selector(name='item_type', kind='inventory-', old_value=None, extra=None):
    """Return a selector for choosing a type."""
    return T.select(name=name, id=name)[
        [[T.option(value=typename,
                   **({'selected': 'true'}
                      if old_value==typename
                      else {})
                   )[typename]
          for typename in (extra or []) + sorted(get_json(f"/{kind}types")['types'])]]]

def edit_type(field_name, value, _item_dict):
    """Return an editor for selecting the type of an item."""
    # For now, it's the same result as not having an edit handler, but
    # I'd like it to put in multiple <select>s plus a way of adding
    # and deleting entries.  Or perhaps a list of checkboxes and a way
    # of adding things?
    return type_selector(name=field_name, old_value=value)

def edit_date(field_name, value, _item_dict):
    """Return a date editor."""
    # For now, it's the same result as not having an edit handler, but
    # I'd like to either put a date picker, or a checker, here.
    return T.input(type='text',
                   name=field_name,
                   value=(value or (datetime.date.today().isoformat()
                                    if field_name == "Date acquired"
                                    else "")))

def edit_equipment_class(field_name, value, _item_dict):
    """Return a selector for equipment class."""
    return T.select(name=field_name)[
        [[T.option(value=opt,
                   **({'selected': 'true'}
                      if value==opt
                      else {}))[opt]
          for opt in ["green", "orange", "red"]]]]

DISPLAY_HANDLERS = {
    'supplies': supplies_value,
    'location': location_value,
    'type': type_value,
    'date': date_value,
    'equipment_class': equipment_class_value,
}

EDIT_HANDLERS = {
    'supplies': edit_supplies,
    'location': edit_location,
    'type': edit_type,
    'date': edit_date,
    'equipment_class': edit_equipment_class,
}

def form_fields(form_type, page_name, field_names, values_dict):
    """Return a table of form fields for setting details of an item.

    All the values in values_dict are presented, and empty values are
    provided for fields names in field_names that are not present in
    values_dict.
    """

    def editor(form_type, field_name, value, admin):
        value_text = (str(value)
                      if isinstance(value, (str, int))
                      else (value[0]
                            if isinstance(value, list) and len(value) > 0
                            else ""))
        indirect = isinstance(value, list) and len(value) > 1 and isinstance(value[1], str)
        value_provenance = value[1] if indirect else None
        field_descr = field_description(form_type, field_name)
        admin_only = field_name.startswith("admin:")
        return (T.span(class_='indirect_definition')["Edit this in ", T.a(href=f"/type/{value_provenance}")[value_provenance]]
                if indirect and not admin
                else ("Only admins can edit this field"
                      if admin_only and not admin
                      else [(EDIT_HANDLERS[field_descr[1]](field_name, value_text, values_dict)
                             if field_descr and (field_descr[1] in EDIT_HANDLERS)
                             else T.input(type='text', name=field_name, value=value_text)),
                            (T.span(class_='indirect_definition')["This is defined in ",
                                                                 T.a(href=f"/type/{value_provenance}")[value_provenance],
                                                                 "; consider editing it there"])
                            if indirect and value_provenance != page_name else []]))

    admin = am_admin()
    all_field_names = list(values_dict.keys())
    for k in field_names:
        if k not in all_field_names:
            all_field_names.append(k)
    return [[T.tr[T.td(class_='attr_table_label')[T.label(for_=field_name)[name_text(form_type, field_name)]],
                  T.td[editor(form_type, field_name, values_dict.get(field_name, ""), admin)]]
             for field_name in all_field_names
             if field_name != page_name]] + [
                     T.tr[T.td[T.label(for_='added_field_name')["New field"],
                               T.input(type='text', name='added_field_name')],
                          T.td[T.input(type='text', name='added_field_value')]]]

def display_fields(form_type, page_name, field_names, values_dict):
    """Return a table of attribute names and values."""

    def linked_value(form_type, field_name, value, values_dict):
        """Return the expressionive structure for an attribute value cell.
        Special handling is applied as relevant."""
        text = value[0] or ""
        defining_type = value[1] or ""
        field_descr = field_description(form_type, field_name)
        return [(DISPLAY_HANDLERS[field_descr[1]](field_name, text, values_dict)
                 if field_descr and (field_descr[1] in DISPLAY_HANDLERS)
                 else (T.a(href=values_dict.get(field_name+"_URL"))[text]
                       if field_name+"_URL" in values_dict
                       else text)),
                (T.span(class_='indirect_definition')[" (defined in ",
                                                      T.a(href=f"/type/{defining_type}")[defining_type],
                                                      ")"]
                 if (isinstance(defining_type, str) and defining_type and defining_type != page_name)
                 else [])]

    all_field_names = list(values_dict.keys())
    for k in field_names:
        if k not in all_field_names:
            all_field_names.append(k)
    return [T.table[[T.tr[T.td(class_='attr_table_label')[name_text(form_type, field_name)],
                          T.td(class_='attr_table_value')[linked_value(form_type, field_name, value, values_dict)]]
                     for field_name in all_field_names
                     if (not field_is_hidden(field_name)
                         and field_name != page_name
                         and (value := values_dict.get(field_name))
                         and value[0] not in ("", None))]]]

def inventory_create_or_edit_form(item_name="", barcode=0, get_existing=True):
    """Generate a form for creating or editing an inventory item."""
    fields = suggested_fields('inventory')
    field_values = get_all_attributes(item_name) if get_existing else {'Type': '35L box'}
    if is_numeric(item_name):
        field_values['Barcode'] = item_name
    else:
        field_values['Name'] = item_name
        field_values['Barcode'] = barcode
    return T.div[T.form(action="/update/inventory_item", method='post')[
        T.input(type='hidden', name='referring_page', value=request.url),
        T.table[form_fields('inventory', item_name, fields, field_values)],
        T.button(type='submit')["Update inventory item" if get_existing else "Create inventory item"]]]

@app.route("/update/inventory_item", methods=['post'])
def update():
    """Receiver address for inventory_create_or_edit_form."""
    post_form("/update/inventory_item", params={
        k: v for k, v in request.form.items() if (v and k != 'referring_page')})
    return redirect(f"/item/{request.form.get('Barcode')}")

def member_property_create_or_edit_form(item_name="", barcode=0, get_existing=True):
    """Generate a form for creating or editing a member property item."""
    fields = suggested_fields('member_property')
    values = get_all_attributes(item_name) if get_existing else {}
    values['Arrival_date'] = datetime.date.today().isoformat()
    if barcode:
        values['Barcode'] = barcode
    return T.div[T.form(action="/update/member_property", method='post')[
        T.input(type='hidden', name='referring_page', value=request.url),
        T.table[form_fields('member_property', item_name, fields, values)],
        T.button(type='submit')["Update member property item" if get_existing else "Create member property item"]]]

def stock_type_create_or_edit_form(item_name="", get_existing=True):
    """Generate a form for editing or creating a stock type."""
    fields = suggested_fields('stock')
    return T.div[T.form(action="/new_stock_item", method='post')[ # TODO: add to API (or rename?)
        T.input(type='hidden', name='referring_page', value=request.url),
        T.table[T.tr[T.td(class_='attr_table_label')[T.label(for_='item_name')["Stock type name"]],
                     T.td[T.input(type='text', name='item_name', value=item_name)]],
                form_fields('stock', item_name, fields,
                            (get_all_attributes(item_name) if get_existing else {}))],
        T.button(type='submit')["Update stock item type" if get_existing else "Create stock item type"]]]

def inventory_type_display_table(type_name, attributes_defined):
    """Return a table representing an inventory type."""
    return T.table[display_fields('types', type_name, attributes_defined.keys(), attributes_defined)]

def keys_except(given_keys, except_these):
    """Return the keys in the first argument, except those also in the second argument."""
    return sorted(set(given_keys) - set(except_these))

def inventory_type_create_or_edit_form(item_name, get_existing=True, existing=None):
    """Return a form for setting values of an edit form for type data.
    The existing values can be passed in, or fetched."""
    fields = suggested_fields('types')
    existing_values = existing or (get_all_attributes(item_name) if get_existing else {})
    return T.div[
        T.form(action="/update/type", method='post')[
            T.input(type='hidden', name='referring_page', value=request.url),
            T.table[form_fields('types', item_name, fields, existing_values)],
            T.button(type='submit')["Update type" if get_existing else "Create type"]]]

def stock_link_barcode_to_stock_type_form(item_name, barcode):
    """Return a form to link a barcode to a stock type."""
    public_data = (barcode_lookup.get_openfoodfacts(barcode, flat=True)
                   or barcode_lookup.get_openproductfacts(barcode)
                   or {})
    return T.div[
        T.p["""Stock items are known by their stock type name, and not by barcode """,
            """because there may be multiple barcodes for each stock type.""",
            """This form is to link a new barcode to an existing or new stock type."""],
        T.form(action="/link_stock_type", method='post')[
        T.input(type='hidden', name='referring_page', value=request.url),
        T.table[T.tr[T.td[T.label(for_='barcode')["Barcode:"]],
                     T.td[T.input(type='text', name='barcode', value=str(barcode))]],
                T.tr[T.td[T.label(for_='type_name')["Type name:"]],
                     T.td[type_selector(name='type_name', kind='stock-',
                                        old_value=item_name, extra=["New stock type"])]],
                T.tr[T.td[T.label(for_='new_stock_type')["New stock type"]],
                     T.td[T.input(type='text', name='new_stock_type',
                                  value=public_data.get('name', ""))]],
                T.tr[T.td[T.label(for_='location')["Location:"]],
                     T.td[location_selector(field_name='location', item_type='any')]],
                T.tr[T.td[T.label(for_='quantity')["Quantity:"]],
                     T.td[T.input(name='quantity', value="1")]],
                form_fields('stocktype', item_name,
                            public_data.keys(),
                            {k: (v, True) for k, v in public_data.items()})],
        T.button(type='submit')["Link stock type"]]]

def show_json(structure):
    """Return an expressionive structure representing some JSON."""
    return T.pre[json.dumps(structure, indent=4)]

@app.route("/link_stock_type", methods=['post'])
def link_stock_type():
    """Receiver for stock type linking."""
    params = dict(request.form)
    if params['type_name'] == "New stock type":
        params['type_name'] = params['new_stock_type']
    del params['new_stock_type']
    result = post_form("/link_stock_type", params=params)
    barcode = params['barcode']
    stock_type = params['type_name']
    return titled_page(
        "Stock type link confirmation",
        T.div()[top_heading(f"Barcode {barcode} linked to stock type {stock_type}"),
                T.p["Barcode ", str(barcode),
                    " is now linked to stock type ",
                    T.a(href=f"/stock/{stock_type}")[stock_type], "."],
                T.h2["Returned value"],
                show_json(result)])

def is_numeric(whatever):
    """Return whether the input is the representation of an integer."""
    return (isinstance(whatever, int)
            or (isinstance(whatever, str) and re.match("^[0-9]+$", whatever)))

@app.route("/new/<hint>/<item>")
def create_something_page(hint, item):
    """Generate a page for creating something (of any kind)."""
    numeric = is_numeric(item)
    barcode = int(item) if numeric else None
    if numeric:
        item = ""
    return titled_page(
        "Create item",
        T.div[top_heading("Create item"),
              T.p[f'"{item or str(barcode)}" was not found in any of our collections.'],
              T.p[f"It looks like it is of type {hint}."],
              T.p["This is your chance to add it to the appropriate collection."
                  if logged_in()
                  else ["You will need to ",
                        T.a(href="/login?next=" + requests.utils.quote(request.path, safe=''))["log in"],
                        " before you can add it."]],
              switchable_panel(switcher_id='creator_switcher',
                               panels={'inventory': inventory_create_or_edit_form(item, barcode, False),
                                       'member_property': member_property_create_or_edit_form(item, barcode, False),
                                       'type': inventory_type_create_or_edit_form(item, False),
                                       'stocktype': stock_type_create_or_edit_form(item, False),
                                       'stockcode': stock_link_barcode_to_stock_type_form(item, barcode)},
                               labels={'inventory': "Inventory item",
                                       'member_property': "Member property",
                                       'type': "Inventory type",
                                       'stocktype': "Stock type",
                                       'stockcode': "Link barcode to stock type"},
                               order=['inventory', 'member_property', 'type', 'stocktype', 'stockcode'],
                               buttons_side='top',
                               initial=hint or 'inventory')],
        body_params={'onload': f"select_version('creator_switcher', '{hint or 'inventory'}');"})

@app.route("/update/type", methods=['post'])
def update_type():
    """Receiver for updating a type."""
    params = dict(request.form.items())
    j = post_form("/update/type", params=params)
    return titled_page("Updated type",
                       [top_heading("Updated type " + params['Name']),
                        T.p["Updated type with result:", show_json(j)]])

@app.route("/new/inventory", methods=['post'])
def new_inventory():
    """Receiver for creating an inventory item."""
    item_name = request.form.get('item_name')
    item_type = request.form.get('item_type')
    barcode = request.form.get('barcode')
    j = post_form("/new/inventory", params=dict(request.form))
    return titled_page("Creating inventory",
                       [top_heading(f"Creating inventory item {item_name} of type {item_type} with barcode {barcode}"),
                        T.p["Creating inventory with result:", show_json(j)]])

@app.route("/update/member_property", methods=['post'])
def new_member_property():
    """Receiver for creating or updating a member property item."""
    j = post_form("/update/member_property", params=dict(request.form))
    return titled_page("Created member property record",
                       [top_heading("Created member property record"),
                        T.p["Creating member property with result:", show_json(j)]])

def get_subtypes(ty):
    """Return the subtypes of a type."""
    return [st for st in get_json(f"/subtypes/{ty}") if st != ty]

def get_parent_types(ty):
    """Return the parent types of a type."""
    return [pt for pt in get_json(f"/parent_types/{ty}") if pt != ty]

def unnumbered_list(elements, path_prefix="", sort_by=None):
    """Return an expressionive structure for an unnumbered list."""
    return T.ul[[T.li[T.a(href=path_prefix+elt)[elt]] for elt in
                 (sorted(elements, key=sort_by)
                  if sort_by is not None
                  else elements)]]

def add_related_types(item, page):
    """Add to a page descriptions of the types related to a given type (parent types, subtypes)."""
    if (parent_types := get_parent_types(item)):
        print("parent types are", parent_types)
        page.append(T.div(class_='parent_types')[
            T.h2[f'Parent types of "{item}"'],
            unnumbered_list(parent_types, path_prefix="/")])
    if (subtypes := get_subtypes(item)):
        page.append(T.div(class_='subtypes')[
            T.h2[f'Subtypes of "{item}"'],
            unnumbered_list(subtypes, sort_by=lambda x: x)])

def search_results_or_create(item, _item_fetch_result):
    """Produce a page for when an item was not found.
    List ambiguous results, or offer to create an item."""

    def location_display(location_name):
        loc = get_json(f"/where/{location_name}")
        shortname = loc['nest'][0]['Name']
        return T.span(class_='name')[T.a(href=f"/item/{shortname}")[shortname],
                                     T.span(class_='explanation')[loc['location']]]

    search_results = get_json("/search", params={'pattern': item})
    page = [top_heading("No exact match"),
            T.p[f'There was no exact match for "{item}".']]
    if (found := any(search_results.values())):
        page.append([T.p["The following partial matches were found:"],
                     [[[T.h2[group.title()],
                        T.table[[T.tr[T.th["Item"], T.th["Location"]]]
                                + [T.tr[T.td[T.a(href=f"/item/{pm['Name']}")[pm['Name']]],
                                      T.td[location_display(pm['Name'])]]
                                 for pm in matches]]]
                       for group, matches in search_results.items()
                       if matches]]])
    page.append([T.p["If none of those is what you meant, you can now " if found else "You can now ",
                     T.a(href=f"/new/inventory/{item}")[f"create {item}"], "."]])
    return titled_page(f"Item {item} not found", page)

@app.route("/find")
def find():
    """Find where an item is stored."""
    name = request.args.get('Name')
    res = get_json(f"/where/{name}")
    return titled_page("Search result",
                       [top_heading(f"Search results for {name}"),
                        T.p[res['item']['Name'], " is ", res['Location']]])

@app.route("/describe")
def describe():
    """Describe an item."""
    return titled_page("Description",
                       [top_heading("Placeholder for a description page"),
                        T.p["Description will go here"]])

@app.route("/update/stock", methods=['post'])
def update_stock():
    """Update the stock level of a stock item in a given location."""
    referring_page = request.form.get('referring_page')
    adjustment = request.form.get('adjustment')
    delta = request.form.get('delta')
    stock_item = request.form.get('stock_item')
    location = request.form.get('location')
    existing = request.form.get('existing')
    post_form("/update/stock", params={
        'adjustment': adjustment,
        'delta': delta,
        'stock_item': stock_item,
        'location': location,
        'existing': existing,
        'referring_page': referring_page,
    })
    return redirect(referring_page)

@app.route("/update/stocktype_item", methods=['post'])
def update_stocktype_item():
    """Receiver to update a stock type item."""
    r = post_form("/update/stocktype_item", params=dict(request.form))
    return titled_page("Stock type update result",
                       T.p[str(r)])

@app.route("/store")
def store():
    """Indicate where an item is stored."""
    return titled_page("Storage confirmation",
                       [top_heading("Storage confirmation"),
                        T.p["Storage confirmation will go here"]])

@app.route("/consume")
def consume():
    """Indicate that a stock item has been used up."""
    return titled_page("Item consumed",
                       [top_heading("Item consumed"),
                        T.p["Consumption record will go here"]])

def location_text(location):
    """Return text to display a location."""
    try:
        details = get_json(f"/details/{location}")
        if not details:
            return ["No location understood from ", location, " so cannot generate a location text from it."]
    except requests.exceptions.HTTPError:
        return ["Could not fetch location data for ", location, "."]
    return [T.span(class_='location')[T.a(href=f"/item/{location}")[details['details']['Name']],
                                      T.span(class_='full_location')[details['details']['Location']]]]

def stock_adjuster_form(item, location, count, selling_on_price=None):
    """Return a stock adjuster form."""
    return T.form(action="/update/stock", method='post')[
        T.input(type='text', name='delta', value="1"),
        T.input(type='submit', name='adjustment', value='-'),
        T.input(type='submit', name='adjustment', value='='),
        T.input(type='submit', name='adjustment', value='+'),
        T.input(type='submit', name='adjustment', value=f'£{selling_on_price}') if selling_on_price else None,
        T.input(type='hidden', name='referring_page', value=request.url),
        T.input(type='hidden', name='stock_item', value=item),
        T.input(type='hidden', name='location', value=location),
        T.input(type='hidden', name='existing', value=str(count)),
    ]

def add_stock_table(page, item, levels=None):
    """Add to a page a table describing the locations this item is held in."""
    editable = logged_in()
    selling_on_price = get_attribute(item, 'Selling_on_price')
    if not levels:
        levels = get_json(f"/stock_levels/{item}")['levels']
    if len(levels) > 0:
        page.append(T.table[
            T.tr[T.th["Location"], T.th["Quantity"], T.th["Adjust by"] if editable else None],
            [[T.tr[
                T.td(class_="stock_item attr_table_label")[
                    location_text(location) if location else T.span(class_="please_add")["Please set a location"]],
                T.td[str(count)],
                None if not editable else T.td[stock_adjuster_form(item, location, count, selling_on_price)],
                T.span(class_='price')[str(selling_on_price)] if selling_on_price else None]
              for location, count in levels.items()]]])
    page.append(T.div[
        T.h2["Add new storage location for ", item],
        T.form(action="/update/stock", method='post')[
            T.input(type='hidden', name='referring_page', value=request.url),
            T.input(type='hidden', name='stock_item', value=item),
            T.input(type='hidden', name='adjustment', value='+'),
            T.table[T.tr[T.td[T.label(for_='location')["Location"]],
                         T.td[location_selector(field_name='location', item_type=item)]],
                    T.tr[T.td[T.label(for_='delta')["Quantity"]],
                         T.td[T.input(name='delta', type='text', value='1')]]],
            T.button(type='submit')["Store stock item"]]])

def expr_join(joiner, exprs):
    """Like a concatenating string join for expressionive expressions."""
    end = len(exprs) - 1
    result = []
    for i, x in enumerate(exprs):
        result.append(x)
        if i < end:
            result.append(joiner)
    return result

def compact_stock_list(item, levels=None):
    """Return a compact (one-line) list of where this kind of stock is kept."""
    if not levels:
        levels = get_json(f"/stock_levels/{item}")['levels']
    return expr_join(", ", [[T.a(href=f"/item/{location}")[location], f"({count})"] for location, count in levels.items()])

def add_details_panels(page, item_name, kind='inventory'):
    """Add to an item's page a switchable panel set for displaying or editing details of that item."""
    fields = suggested_fields(kind)
    values = get_all_attributes(item_name)
    displayed_fields = display_fields(kind, item_name, fields, values)
    if 'Parent' in displayed_fields: # belongs to the type
        del displayed_fields['Parent']
    if not logged_in():
        page.append(T.div(class_='details')[
            T.h2["Further details"],
            displayed_fields])
        return
    page.append(T.div(class_='details')
                [T.h2["Further details"],
                 switchable_panel(switcher_id='display_or_edit_switcher',
                                  panels={
                                      'display': displayed_fields,
                                      'edit': T.form(action=f"/update/{kind}_item", method='post')[
                                          T.table[form_fields(kind, item_name, fields, values)],
                                          T.input(type='hidden', name='item_name', value=item_name),
                                          T.input(type='hidden', name='kind', value=kind),
                                          T.input(type='hidden', name='referring_page', value=request.url),
                                          T.input(type='submit', value="Update", method='post')
                                      ]},
                                  labels={'display': "Display",
                                          'edit': "Edit"},
                                  order=['display', 'edit'],
                                  buttons_side='top',
                                  initial='display')])

def add_supplies_details(page, supplies):
    """Add to a page details of the supplies used by this item."""
    page.append(T.div(class_='supplies')[
        T.div(class_='supplies')[
            T.h2["Consumables used"],
            T.ul[[T.li[T.a(href=f"/stock/{k}")[k],
                       compact_stock_list(k),
                       T.ul[[T.li[str(ve)] for ve in v]]]
                  for k, v in supplies.items()]]]])

@app.route("/type/<typename>")
def type_item_home(typename):
    """Return a page describing a type."""
    title = f'Details of type "{typename}"'
    page = [top_heading(title)]
    if (attributes_defined := get_json(f"/attributes_defined_by_type/{typename}")):
        fields_display = inventory_type_display_table(typename, attributes_defined)
        if not logged_in():
            page.append(fields_display)
        else:
            page.append(switchable_panel(
                switcher_id='display_or_edit_types_switcher',
                panels={
                    'edit': inventory_type_create_or_edit_form(typename,
                                                               get_existing=True,
                                                               existing=attributes_defined),
                    'display': fields_display,
                },
                labels={'display': "Display", 'edit': "Edit"},
                order=['display', 'edit'],
                buttons_side='top',
                initial='display'))
    if (supplies := get_json(f"/supplies/{typename}")):
        add_supplies_details(page, supplies)
    add_related_types(typename, page)
    page.append([T.h2[f'Items of type "{typename} and of its subtypes"'],
                 list_for_type(typename)])
    return titled_page(title,
                       T.div(class_="types_page")[page],
                       body_params={'onload': "select_version('display_or_edit_types_switcher', 'display');"})

def barcode_membership_number(barcode):
    """Return the membership number part of a member's property barcode."""
    return int(("%013d" % barcode)[3:9])

def barcode_member_item_number(barcode):
    """Return the part of a member's property barcode that the member uses to distinguish between the items
    that they have brought in."""
    return int(("%013d" % barcode)[9:13])

@app.route("/inventory/<item>")
def inventory_item_home(item, api_res=None):
    """Return a page describing an inventory item."""
    if api_res is None:
        api_res = get_json(f"/item/{item}")
    from_barcode = is_numeric(item)
    details = get_json(f"/details/{item}")
    item_name = api_res['name']
    item_type = api_res['type']
    title = f"{item_name} ({item_type})"
    summary = [item_name, " is an inventory item ",
               summarise_location(details['nest']),
               " of type ", T.a(href=f"/type/{item_type}")[item_type]]
    if (equipment_class := get_attribute(item, 'Equipment_class', default=None)):
        summary.append([" and is ",
                        T.span(class_=equipment_class)[equipment_class, " equipment"]])
    summary.append(".")
    page = [T.div[top_heading("Inventory item: " + title,
                              class_='mover_focus' if from_barcode and logged_in() else 'search_focus'),
                  T.p[summary]]]
    panels = []
    if (picture := get_attribute(item, 'picture', local_only=False)):
        panels.append(T.div(class_='picture')[T.img(src=picture)])
    if (supplies := get_json(f"/supplies/{item_name}")):
        add_supplies_details(panels, supplies)
    contents = get_json(f"/contents/{item}")
    if (inventory := contents['inventory']):
        panels.append(T.div(class_='contents')[
            T.h2["Inventory contents"],
            T.ul[[T.li[T.span(class_="inv_item")[T.a(href=f"/item/{dweller['Name']}")[dweller['Name']]]]
                  for dweller in sorted(inventory, key=lambda d: d['Name'])]]])
    if (member_property := contents['member_property']):
        panels.append(T.div[T.h2["Member property"],
                            T.table[T.tr[T.th["Barcode"], T.th["Member"], T.th["#"], T.th["Description"], T.th["Arrival date"],],
                                    [[T.tr[T.td[prop['Barcode']],
                                           T.td[barcode_membership_number(prop['Barcode'])],
                                           T.td[barcode_member_item_number(prop['Barcode'])],
                                           T.td[prop['Description']],
                                           T.td[prop['Arrival_date']]]
                                      for prop in member_property]]]])
    if (stock_contents := contents['stock']):
        panels.append(
            T.div[T.h2["Stock contents"],
                  T.table[T.tr[T.th["Item"], T.th["Quantity"], T.th["Minimum stock"], T.th["Order size"], T.th["Adjustments"]],
                          [T.tr[T.td(class_="stock_item")[T.a(href=f"/stock/{dweller['Name']}")[dweller['Name']]],
                                T.td[str(dweller['Quantity'])],
                                T.td[str(dweller.get("Minimum_stock", 0))],
                                T.td[str(dweller.get("Order_size", 0))],
                                T.td[stock_adjuster_form(dweller['Name'], item_name, dweller['Quantity'])]]
                                     for dweller in stock_contents]]])
    if (types := details.get('types')):
        panels.append(wrap_box(T.div[T.h2["Types"],
                                     T.ul[[T.li[T.span(class_="type")[T.a(href=f"/type/{t}")[t]]] for t in types]]],
                               T.img(src=f"/barcode/{details['details']['Barcode']}")))
    add_details_panels(panels, item_name, api_res['kind'])
    page.append(wrap_box(*panels))
    return titled_page(title, page,
                       body_params={'onload': "main_page_setup();"},
                       header_params={'current_item': item_name,
                                      'item_page': True,
                                      'focus_mover': from_barcode})

@app.route("/stock/<stocktype>")
def stock_item_home(stocktype):
    """Return a page about a type of stock."""
    from_barcode = is_numeric(stocktype)
    try:
        data = get_json(f"/stock_levels/{stocktype}")
    except requests.exceptions.HTTPError:
        return titled_page(stocktype,
                           [top_heading("No such stock: " + stocktype,
                                        ),
                            T.p["Stock type ", stocktype , " not found"]])
    page = [T.div[top_heading("Stock: " + stocktype,
                              class_='mover_focus' if from_barcode and logged_in() else 'search_focus')]]
    add_stock_table(page, stocktype, levels=data['levels'])
    # details = get_json(f"/stock_details/{stocktype}") # TODO: what was I going to use these for?
    add_details_panels(page, stocktype, 'stocktype')
    return titled_page(stocktype, page,
                       header_params={'stock_page': True,
                                      'current_item': stocktype,
                                      'focus_mover': from_barcode},
                       body_params={'onload': "main_page_setup();"})

# These are the functions to call to make "home" pages for various
# kinds of item.  They are called with the item name as the first
# argument, and the result of calling the API endpoint /item on the
# item name as the second argument.
ITEM_HOME_DISPATCH = {
    'inventory': inventory_item_home,
    'type': lambda item, _api_res: type_item_home(item),
    'stock': lambda item, _api_res: stock_item_home(item),
    'unknown': search_results_or_create,
    'new_inventory': lambda _item, api_res: redirect(f"/new/inventory/{api_res['barcode']}"),
    'new_member_property': lambda _item, api_res: redirect(f"/new/member_property/{api_res['barcode']}"),
    'new_stock': lambda _item, api_res: redirect(f"/new/stockcode/{api_res['barcode']}"),
}

@app.route("/<item>")
def item_home(item=None):
    """Display the home page for an item.
    This is the dispatch function for all the kinds of item."""
    if item is None:
        item = request.args.get('item')
    api_res = get_json(f"/item/{item}")
    kind = api_res['kind']
    if kind not in ITEM_HOME_DISPATCH:
        kind = 'inventory'
    return ITEM_HOME_DISPATCH[kind](item, api_res)

def list_for_type(typename):
    """Return the expressionive structure listing the things of the given typename."""
    things = get_json(f"/list_type/{typename}")
    return (T.ul[[T.li[T.a(href=f"/{thing['Name']}")[thing['Name']]]
                  for thing in sorted(things, key=lambda thing: thing['Name'])]]
            if things
            else T.p["No items found."])

@app.route("/<typename>/list")
def type_list(typename):
    """Return a page listing the known types."""
    return titled_page("Type list",
                       T.div[top_heading("List of " + typename),
                             list_for_type(typename)])

@app.route("/<item>/details")
def get_details(item):
    """Return the details of an item."""
    return titled_page("Details",
                       [top_heading("Details"),
                        T.div["details of ", item, " will go here."]])

if __name__ == "__main__":
    app.run(debug=True)
