"""EPFL Data Index: the typical uses of the client, one function each.

    python examples/usage.py            # runs them all
    python examples/usage.py experts    # or one of them, by name

It needs the OPENSEARCH_* variables, in the environment or in a `.env` file
(see README.md). Every function prints what it finds; copy the one you need.
The last one, `own_documents`, creates a small collection and deletes it again.
"""
import sys

import pandas as pd
from dotenv import load_dotenv

import epfl_data_index as edi

pd.set_option("display.width", 160)
pd.set_option("display.max_columns", 20)
pd.set_option("display.max_colwidth", 70)


def by_topic():
    """Search by topic: the documents closest in meaning to a text, whatever their type."""
    for doc in edi.search("perovskite solar cells", size=5):
        print(f"{doc['_score']:.2f}  {doc['type']:12} {doc['name'][:80]}")

    # One type only, as a table. `type` also takes a list: ["publication", "grant"].
    units = edi.search("perovskite solar cells", type="unit", size=5, as_dataframe=True)
    print(units[["acronym", "unit_name", "unit_type", "_score"]])


def experts():
    """Who works on a topic at EPFL today? Search researchers, then filter the results.

    A search ranks by meaning only: to restrict on a field, ask for more
    results than you need and filter them.
    """
    people = edi.search("quantum sensing with diamond defects", type="professor", size=100, as_dataframe=True)
    current_professors = people[people.is_professor & (people.at_epfl == True)]  # noqa: E712
    for person in current_professors.head(8).to_dict("records"):
        unit = person["units"][0]["acronym"] if person["units"] else "-"
        print(f"{person['_score']:.2f}  {person['name']:30} {unit:10} {len(person['publications'])} publications")


def similar_to_a_document():
    """Nearest neighbours of a document: what is close to this lab, this call, this person?"""
    lab = edi.search("photovoltaics and thin film electronics", type="unit", size=1)[0]
    print(f"Closest to {lab['acronym']} ({lab['id']}):")

    print(" units")
    for unit in edi.knn(lab["id"], type="unit", size=5):
        print(f"   {unit['_score']:.2f}  {unit['acronym']:10} {unit['unit_name']}")

    print(" EU calls it could answer")
    for call in edi.knn(lab["id"], type="eu_call", size=5):
        print(f"   {call['_score']:.2f}  {call['id']:40} {call['name'][:70]}")


def match_a_call():
    """The other way round: which researchers are closest to what an EU call asks for?"""
    call = edi.search("clean hydrogen production", type="eu_call", size=1)[0]
    print(f"{call['id']}: {call['name']}")
    people = edi.knn(call["id"], type="professor", size=50, as_dataframe=True)
    print(people[people.at_epfl == True][["name", "sciper", "is_professor", "_score"]].head(10))  # noqa: E712


def a_researcher():
    """One document by its ID: a person by sciper, with their units and publications."""
    sciper = edi.search("dye-sensitized solar cells", type="professor", size=1)[0]["sciper"]   # or one you know
    person = edi.get(f"professor:{sciper}")
    print(person["name"], "|", [unit["acronym"] for unit in person["units"]], "| professor:", person["is_professor"],
          "| at EPFL:", person["at_epfl"])
    publications = pd.DataFrame(person["publications"])
    print(f"{len(publications)} publications; per year:")
    print(publications.year.value_counts().sort_index().to_string())

    print("Researchers with the closest profile:")
    for other in edi.knn(person["id"], type="professor", size=5):
        print(f"   {other['_score']:.2f}  {other['name']}")


def everything_of_a_type():
    """All the documents of a type as a table, to count and filter yourself."""
    units = edi.fetch_all("unit", as_dataframe=True)
    print(f"{len(units)} units; by type:")
    print(units.unit_type.value_counts().head(6).to_string())

    labs = units[units.unit_type == "Laboratoire"].copy()
    labs["professors"] = labs.professors.map(len)
    labs["publications"] = labs.publications.map(len)
    print(labs.sort_values("publications", ascending=False)[["acronym", "acronym_level_2", "professors", "publications"]].head(8))
    # fetch_all("professor") takes about a minute, fetch_all("publication") several: 139,000 documents.


def epfl_output_on_a_topic():
    """Publications on a topic that were written at EPFL, with their labs."""
    found = edi.search("machine learning for protein design", type="publication", size=200, as_dataframe=True)
    at_epfl = found[found.written_at == "EPFL"]
    print(f"{len(at_epfl)} of the {len(found)} closest publications were written at EPFL")
    for publication in at_epfl.head(8).itertuples():
        labs = ", ".join(unit["acronym"] for unit in publication.units) or "-"
        print(f"{publication.year}  {publication.title[:70]:70}  {labs}")
    labs = at_epfl.explode("units").dropna(subset=["units"]).units.map(lambda unit: unit["acronym"])
    print("Labs with the most of them:", labs.value_counts().head(5).to_dict())


def own_documents():
    """Add your own documents to the index as a collection, search them with the rest, delete them."""
    name = "usage-example"
    if name in edi.list_collections():
        edi.delete_collection(name)
    edi.create_collection(name)
    try:
        edi.add_documents(name, [
            edi.Document(
                id="startup:1",            # unique in the whole index: start it with a type of your own
                type="startup",
                name="Heliofacade SA",
                text="Heliofacade develops semi-transparent perovskite solar modules integrated in building facades.",
            ),
            edi.Document(
                id="startup:2", type="startup", name="Aquasense SA",
                text="Aquasense builds low-cost optical sensors that monitor micropollutants in lake and river water.",
            ),
        ])
        print(edi.search("monitoring water quality", type="startup", as_dataframe=True)[["id", "name", "_score"]])

        print("Researchers closest to startup:1")
        for person in edi.knn("startup:1", type="professor", size=5):
            print(f"   {person['_score']:.2f}  {person['name']}")
    finally:
        edi.delete_collection(name)  # removes the collection and its documents; cannot be undone


EXAMPLES = [by_topic, experts, similar_to_a_document, match_a_call, a_researcher, everything_of_a_type,
            epfl_output_on_a_topic, own_documents]

if __name__ == "__main__":
    load_dotenv()
    wanted = sys.argv[1:] or [example.__name__ for example in EXAMPLES]
    for example in EXAMPLES:
        if example.__name__ in wanted:
            print(f"\n=== {example.__name__}: {example.__doc__.splitlines()[0]}")
            example()
