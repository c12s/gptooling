from textx import metamodel_from_file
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
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
MONGO_URI = "mongodb://localhost:27017"
MONGO_DB_NAME = "graphgen_test"
NEO4J_URI = "neo4j://127.0.0.1:7687"
NEO4J_USER = "neo4j"
NEO4J_PASSWORD = "graphgen"
POSTGRES_DSN = "dbname=graphgen user=postgres password=postgres host=localhost"

EXPORTERS = {
    "MongoDB": {
        "to_file": lambda model, stream, output_path, add_index: mongo_export_to_files(
            model, stream, output_path, add_index=add_index
        ),
        "to_db": lambda model, stream, add_index: run_against_mongo(
            model, stream,
            uri=MONGO_URI,
            db_name=MONGO_DB_NAME,
            add_index=add_index,
        ),
    },

    "Neo4j": {
        "to_file": lambda model, stream, output_path, add_index: neo4j_export_to_file(
            model, stream, output_path, add_index=add_index
        ),
        "to_db": lambda model, stream, add_index: run_against_neo4j(
            model, stream,
            uri=NEO4J_URI,
            user=NEO4J_USER,
            password=NEO4J_PASSWORD,
            add_index=add_index,
        ),
    },

    "PostgreSQL": {
        "to_file": lambda model, stream, output_path, add_index: postgres_export_to_file(
            model, stream, output_path, add_index=add_index
        ),
        "to_db": lambda model, stream, add_index: run_against_postgres(
            model, stream,
            dsn=POSTGRES_DSN,
            add_index=add_index,
        ),
    },
}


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
            start = time.perf_counter()
            stream = generate_dataset_streaming(model, seed=seed, batch_size=batch_size)
            print(f"  Writing in database {target}...")
            exporter["to_db"](model, stream, add_index)
            timings[target]["to_db_total"] = time.perf_counter() - start
            print(f"  [time] generating + writing (to_db): {timings[target]['to_db_total']:.4f}s")

    return timings


def main():
    test_cases = sorted((PROJECT_ROOT / "examples").glob("test_case*neo.gg"))
    if not test_cases:
        raise FileNotFoundError(
            f"No test_case files ending with 'neo.gg' found in {PROJECT_ROOT / 'examples'}"
        )

    for test_case in test_cases:
        model = load_model(test_case)

        print(f"\nTEST CASE: {test_case.name}")
        print("\nMODEL:")
        print(model)

        try:
            validate_model(model)
            print("Model is valid.\n")
        except ValidationError as e:
            print(e)
            raise SystemExit(1)

        print("=" * 50)
        print("TEST: only generating")
        print("=" * 50)
        measure_generation(model, seed=42, batch_size=10)

        print("\n" + "=" * 50)
        print("EXPORT: generating + writing, into targets")
        print("=" * 50)
        timings = export_for_targets(model, model.spec.targets)

        print("\n" + "=" * 50)
        print(f"Time for {test_case.name}:")
        print("=" * 50)
        for target, t in timings.items():
            for key, duration in t.items():
                print(f"  {target} [{key}]: {duration:.4f}s")


if __name__ == "__main__":
    main()