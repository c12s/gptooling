from textx import metamodel_from_file
import psycopg2
from neo4j import GraphDatabase
from psycopg2 import sql
from pymongo import MongoClient

from model.classes import (PropertyDef, NodeDef, CardinalityDef, EdgeDef,
    DataAmount, ClassPercentage, SharingSpec, GenerateSpec, HeightDef, GraphGenModel,
    IntType, FloatType, StringType, EnumType, BoolType, DateType
)
from interpreter.validator import validate_model, ValidationError
from interpreter.generat_data import generate_dataset_streaming

from export.mongo_exporter import export_to_files as mongo_export_to_files
from export.mongo_exporter import run_against_mongo
from export.neo4j_exporter import run_against_neo4j
from export.postgres_exporter import run_against_postgres
from export.neo4j_exporter import export_to_file as neo4j_export_to_file
from export.postgres_exporter import export_to_file as postgres_export_to_file
from timing import Stats, timed_stream
import time
from pathlib import Path
import csv

PROJECT_ROOT = Path(__file__).resolve().parent
MONGO_URI = "mongodb://localhost:27017"
MONGO_DB_NAME = "graphgen_test"
NEO4J_URI = "neo4j://127.0.0.1:7687"
NEO4J_USER = "neo4j"
NEO4J_PASSWORD = "graphgen"
POSTGRES_DSN = "dbname=graphgen user=postgres password=postgres host=localhost"
REPETITIONS = 10
SEED = 42
BATCH_SIZE = 500
RESULTS_DIR = PROJECT_ROOT / "results"
NEO4J_DELETE_BATCH_SIZE = 10_000

EXPORTERS = {
    "MongoDB": {
        "to_file": lambda model, stream, output_path, add_index: mongo_export_to_files(
            model, stream, output_path, add_index=add_index
        ),
        "to_db": lambda model, stream, add_index, stats=None: run_against_mongo(
            model, stream, uri=MONGO_URI, db_name=MONGO_DB_NAME,
            add_index=add_index, clear_existing=False, stats=stats,
        ),
    },

    "Neo4j": {
        "to_file": lambda model, stream, output_path, add_index: neo4j_export_to_file(
            model, stream, output_path, add_index=add_index
        ),
        "to_db": lambda model, stream, add_index, stats=None: run_against_neo4j(
            model, stream,
            uri=NEO4J_URI,
            user=NEO4J_USER,
            password=NEO4J_PASSWORD,
            add_index=add_index,
            stats=stats,
        ),
    },

    "PostgreSQL": {
        "to_file": lambda model, stream, output_path, add_index: postgres_export_to_file(
            model, stream, output_path, add_index=add_index
        ),
        "to_db": lambda model, stream, add_index, stats=None: run_against_postgres(
            model, stream,
            dsn=POSTGRES_DSN,
            add_index=add_index,
            stats=stats,
        ),
    },
}


def _edge_table_name(edge):
    return f"{edge.source.name}_{edge.name}_{edge.target.name}"


def clear_database(model, target):
    if target == "MongoDB":
        client = MongoClient(MONGO_URI)
        try:
            db = client[MONGO_DB_NAME]
            collection_names = {node.name for node in model.nodes}
            collection_names.update(_edge_table_name(edge) for edge in model.edges)
            for collection_name in collection_names:
                db[collection_name].drop()
        finally:
            client.close()
        return

    if target == "Neo4j":
        driver = GraphDatabase.driver(
            NEO4J_URI,
            auth=(NEO4J_USER, NEO4J_PASSWORD),
        )
        try:
            with driver.session() as session:
                result = session.run(
                    "MATCH (n) "
                    "WHERE any(label IN labels(n) WHERE label IN $labels) "
                    "AND any(prefix IN $prefixes WHERE n.gen_id STARTS WITH prefix) "
                    "CALL { WITH n DETACH DELETE n } "
                    f"IN TRANSACTIONS OF {NEO4J_DELETE_BATCH_SIZE} ROWS",
                    labels=[node.name for node in model.nodes],
                    prefixes=[f"{node.name}_" for node in model.nodes],
                )
                result.consume()
        finally:
            driver.close()
        return

    if target == "PostgreSQL":
        conn = psycopg2.connect(POSTGRES_DSN)
        try:
            with conn:
                with conn.cursor() as cursor:
                    node_tables = []
                    for node in model.nodes:
                        cursor.execute(
                            "SELECT to_regclass(%s)",
                            (sql.Identifier(node.name).as_string(conn),),
                        )
                        if cursor.fetchone()[0] is not None:
                            node_tables.append(sql.Identifier(node.name))

                    if node_tables:
                        cursor.execute(
                            sql.SQL("TRUNCATE TABLE {} CASCADE").format(
                                sql.SQL(", ").join(node_tables)
                            )
                        )
        finally:
            conn.close()
        return

    raise ValueError(f"Unsupported database target: {target}")


def load_model(model_path):
    mm = metamodel_from_file(
        str(PROJECT_ROOT / "grammar" / "graphGenBase.tx"),
        classes=[
            GraphGenModel, NodeDef, PropertyDef,
            IntType, FloatType, StringType, EnumType, BoolType, DateType,
            EdgeDef, CardinalityDef, DataAmount, GenerateSpec,
            ClassPercentage, SharingSpec, HeightDef,
        ]
    )
    return mm.model_from_file(str(model_path))


def measure_generation(model, seed=42, batch_size=10):
    node_counts = {}
    edge_counts = {}
    batch_log = []

    start = time.perf_counter()
    for kind, type_name, batch in generate_dataset_streaming(model, seed=seed, batch_size=batch_size):
        batch_log.append((kind, type_name, len(batch)))
        if kind == "node":
            node_counts[type_name] = node_counts.get(type_name, 0) + len(batch)
        else:
            edge_counts[type_name] = edge_counts.get(type_name, 0) + len(batch)
    duration = time.perf_counter() - start

    print(f"\n[Generating] Duration: {duration:.4f} sec")

    # print("\nUkupno po tipu (streaming):") #if you need uncomment this part
    # for t, c in node_counts.items():
    #     print(f"  Node {t}: {c}")
    # for t, c in edge_counts.items():
    #     print(f"  Edge {t}: {c}")

    return duration


def export_for_targets(model, targets, output_dir="output", seed=42,
                        batch_size=500, to_file=False, to_db=True):
    add_index = model.spec.add_index
    timings = {}
    for target in targets:
        exporter = EXPORTERS.get(target)
        if exporter is None:
            print(f"[WARNING] Unknown or unsupported target '{target}', skipping.")
            continue

        print(f"\n--- Export for target: {target} ---")
        timings[target] = {}

        if to_file:
            start = time.perf_counter()
            stream = generate_dataset_streaming(model, seed=seed, batch_size=batch_size)
            path = f"{output_dir}/{target.lower()}"
            print(f"  writing into files: {path}")
            exporter["to_file"](model, stream, path, add_index)
            timings[target]["to_file"] = time.perf_counter() - start
            print(f"  [time] to_file: {timings[target]['to_file']:.4f}s")

        if to_db:
            clear_database(model, target)
            stats = Stats()
            stream = timed_stream(
                generate_dataset_streaming(model, seed=seed, batch_size=batch_size), stats
            )
            t0 = time.perf_counter()
            exporter["to_db"](model, stream, add_index, stats)
            total = time.perf_counter() - t0
            timings[target]["to_db"] = {
                "gen": stats.gen, "prep": stats.prep, "db": stats.db,
                "total": total,
                "rest": total - stats.gen - stats.prep - stats.db,
            }

    return timings

def append_row(path, row):
    new = not Path(path).exists()
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)

def build_row(test_case, model, target, repetition, t):
    sharing = model.spec.sharing_for("USES_LAYER")
    return {
        "test_case": test_case.name,
        "target": target,
        "size": model.spec.total.resolved(),
        "index": model.spec.add_index,
        "uses_layer_sharing": sharing.mode if sharing else "Shared",
        "height_max": model.spec.height.max if model.spec.height else "",
        "repetition": repetition,
        "seed": SEED,
        "batch_size": BATCH_SIZE,
        "gen_s": round(t["gen"], 6),
        "prep_s": round(t["prep"], 6),
        "add_s": round(t["db"], 6),
        "total_s": round(t["total"], 6),
        "rest_s": round(t["rest"], 6),
    }

def main():
    test_cases = sorted((PROJECT_ROOT / "examples").glob("test_case*pg.gg"))
    if not test_cases:
        raise FileNotFoundError(
            f"No test_case files ending with 'pg.gg' found in {PROJECT_ROOT / 'examples'}"
        )

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    for test_case in test_cases:
        results_csv = RESULTS_DIR / f"{test_case.stem}.csv"
        model = load_model(test_case)
        print(f"\nTEST CASE: {test_case.name}")
        try:
            validate_model(model)
        except ValidationError as e:
            print(e)
            raise SystemExit(1)

        for repetition in range(1, REPETITIONS + 1):
            print(f"\n[{test_case.name}] repetition {repetition}/{REPETITIONS}")
            timings = export_for_targets(
                model, model.spec.targets, seed=SEED, batch_size=BATCH_SIZE
            )
            for target, t in timings.items():
                if "to_db" not in t:
                    continue
                append_row(results_csv, build_row(test_case, model, target, repetition, t["to_db"]))
                print(f"  {target}: add={t['to_db']['db']:.4f}s gen={t['to_db']['gen']:.4f}s")


if __name__ == "__main__":
    main()