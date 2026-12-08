#!/usr/bin/env python3

"""Preprocess data from CSV files.

 - convert the named location fields to numbers

"""

import argparse
import csv
import os
import re

HEADERS = "Barcode,Name,Description,Location,Type,Class,Manufacturer,Model,Serial number,Power,PAT class,PAT date,PAT status,PAT due".split(",")
TEMP_NUMBER_BASE = 420000100000

def get_args():
    """Parse the command-line args."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--action")
    parser.add_argument("--output")
    parser.add_argument("--types")
    parser.add_argument("filename")
    return vars(parser.parse_args())

def types_table(filename):
    """Read a types table into a dictionary, keyed by name."""
    with open(filename) as raw_stream:
        return {row['Name']: row
                for row in csv.DictReader(raw_stream)}

def check_types_hierarchy(_filename, _output, types):
    """Check that all types have parent types.
    There will be just a few exceptions."""
    data = types_table(types)
    for row in data.values():
        if row['Parent'] == "":
            print("Top-level type:", row['Name'])
        elif row['Parent'] not in data:
            print("Parent", row['Parent'], "not defined for type", row['Name'])

def check_item_types(filename, _output, types):
    """Check that all items have types, and that those types are defined."""
    type_data = types_table(types)
    for item in by_field(filename).values():
        if (typename := item.get('Type', "<unspecified>")) not in type_data:
            print("Missing type", typename, "for item", item.get('Name', "anonymous"), "in row", item)

def check_names(filename, _output, _types):
    """Check that all names are present and unique."""
    with open(os.path.expandvars(filename)) as instream:
        by_name = {}
        for row in csv.DictReader(instream):
            name = row['Name']

def check_locations_defined_before_use(filename, _output, _types):
    """Check that each location is defined before it is used."""
    with open(os.path.expandvars(filename)) as instream:
        locations = set()
        for row in csv.DictReader(instream):
            if row['Location'] not in locations:
                print(row['Name'], "uses location", row['Location'], "which is not yet defined")
            locations.add(row['Name'])

def by_field(filename, field='Name'):
    """Read a table file into a dictionary, keying it by a given field."""
    with open(os.path.expandvars(filename)) as raw_stream:
        result = {row[field]: row
                  for row in csv.DictReader(raw_stream)}
        match field:
            case 'Name':
                result[""]={'Barcode': 0}
            case 'Barcode':
                result[0] = ""
        return result

def preprocess_inventory(filename, output, row_function, key_field='Name'):
    """Run a row-checking function against all entries in a table."""
    data = by_field(filename, key_field)
    with open(os.path.expandvars(output), 'w') as outstream:
        writer = csv.DictWriter(outstream, HEADERS)
        writer.writeheader()
        for row in data.values():
            if row.get('Barcode'): # skip unbarcoded items
                try:
                    row_function(row, data)
                except Exception as e:
                    print("Problem", e, "when processing", row)
                writer.writerow(row)

def check_duplicates(filename, _output, _types):
    """Check for duplicate names or barcodes."""
    by_name = {}
    by_barcode = {}
    with open(os.path.expandvars(filename)) as instream:
        for row in csv.DictReader(instream):
            try:
                name = row['Name']
                if name in by_name:
                    print("Duplicate by name:", name, "while reading", row, "but already got", by_name[name])
                by_name[name] = row
                barcode = row['Barcode']
                if barcode in by_barcode:
                    print("Duplicate by barcode:", barcode, "while reading", row, "but already got", by_barcode[barcode])
                by_barcode[barcode] = row
            except Exception as e:
                print("Problem", e, "in checking row", row)

def location_names_to_numbers(filename, output, _types):
    """Convert location names to numbers, for import into the database."""
    def location_name_to_number(row, data):
        row['Location'] = data[row.get('Location', "")]['Barcode']
    preprocess_inventory(filename, output, location_name_to_number)

def location_numbers_to_names(filename, output, _types):
    """Convert location numbers to names, for showing to humans."""
    def location_number_to_name(row, data):
        row['Location'] = data[row['Location']]['Name']
    preprocess_inventory(filename, output, location_number_to_name, "Barcode")

def add_temporary_numbers(filename, output, _types):
    """Add dummy barcode numbers to entries that don't have a barcode number."""
    issuer = TEMP_NUMBER_BASE
    def number_row(row, _data):
        nonlocal issuer
        if not row['Barcode']:
            row['Barcode'] = issuer
            issuer += 1
    preprocess_inventory(filename, output, number_row)

def remove_temporary_numbers(filename, output, _types):
    """Strip out any temporary barcode numbers."""
    def denumber_row(row, _data):
        if row['Barcode'] >= TEMP_NUMBER_BASE:
            row['Barcode'] = ""
    preprocess_inventory(filename, output, denumber_row)

def fill_in_numbers(filename, output, _types):
    """Number drawers and shelves systematically in their names.
    Old names are transferred to the description field."""
    with open(
            os.path.expandvars(filename)) as instream, open(
                os.path.expandvars(output), 'w') as outstream:
        writer = csv.DictWriter(outstream, HEADERS)
        shelf_set_count = 0
        drawer_set_count = 0
        shelf_count = 1
        drawer_count = 1
        shelving_location = ""
        drawage_location = ""
        writer.writeheader()
        for row in csv.DictReader(instream):
            name = row['Name']
            match row['Type']:
                case 'drawers':
                    drawer_set_count += 1
                    drawer_count = 1
                    if not re.match(".+\\([0-9]+\\)$", name):
                        if not row.get('Description'):
                            row['Description'] = name
                        drawage_location = f"Drawers {drawer_set_count}"
                        row['Name'] = drawage_location
                case 'shelves':
                    shelf_set_count += 1
                    shelf_count = 1
                    if not re.match(".+\\([0-9]+\\)$", name):
                        if not row.get('Description'):
                            row['Description'] = name
                        shelving_location = f"Shelves {shelf_set_count}"
                        row['Name'] = shelving_location
                case 'drawer':
                    if name == "":
                        row['Name'] = f"Drawer {drawer_set_count}.{drawer_count}"
                        drawer_count += 1
                        row['Location'] = drawage_location
                case 'shelf':
                    if name == "":
                        row['Name'] = f"Shelf {shelf_set_count}.{shelf_count}"
                        shelf_count += 1
                        row['Location'] = shelving_location
            writer.writerow(row)

ACTIONS = {
    "to-names": location_numbers_to_names,
    "to-numbers": location_names_to_numbers,
    "add-temps": add_temporary_numbers,
    "remove-temps": remove_temporary_numbers,
    "check-types-hierarchy": check_types_hierarchy,
    "check-types": check_item_types,
    "check-locations-defined": check_locations_defined_before_use,
    "check-duplicates": check_duplicates,
    "fill-in": fill_in_numbers,
}

def main(filename, output, action, types):
    """The top-level function to call the others.
    Looks up the action in a table of functions to call, and calls the result."""
    ACTIONS[action](filename, output, types)

if __name__ == "__main__":
    main(**get_args())
