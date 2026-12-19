import csv
import time
from pathlib import Path

import psycopg2
from psycopg2 import sql
from neo4j import GraphDatabase
from pymongo import MongoClient

import cli
from export.mongo_exporter import run_against_mongo
from interpreter.generat_data import generate_dataset_streaming
from interpreter.validator import validate_model


RUNS = 10
NEO4J_DELETE_BATCH_SIZE = 10_000
DEFAULT_MODEL = cli.PROJECT_ROOT / "examples" / "example.gg"


def normalize_target(target):
    name = getattr(target, "name", target)
    normalized = str(name).lower()
    targets = {
        "neo4j": "Neo4j",
        "postgresql": "PostgreSQL",
        "mongodb": "MongoDB",
    }
    try:
        return targets[normalized]
    except KeyError as exc:
        raise ValueError(f"Unsupported database target: {name}") from exc


def _edge_table_name(edge):
    return f"{edge.source.name}_{edge.name}_{edge.target.name}"


def clear_database(model, target):
    if target == "MongoDB":
        client = MongoClient(cli.MONGO_URI)
        try:
            db = client[cli.MONGO_DB_NAME]
            collection_names = {node.name for node in model.nodes}
            collection_names.update(_edge_table_name(edge) for edge in model.edges)
            for collection_name in collection_names:
                db[collection_name].drop()
        finally:
            client.close()
        return

    if target == "Neo4j":
        driver = GraphDatabase.driver(
            cli.NEO4J_URI,
            auth=(cli.NEO4J_USER, cli.NEO4J_PASSWORD),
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
        conn = psycopg2.connect(cli.POSTGRES_DSN)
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


def run_benchmarks(model_path=DEFAULT_MODEL, output_path=None, runs=RUNS):
    model_path = Path(model_path)
    output_path = Path(output_path) if output_path is not None else model_path.with_suffix(".csv")
    model = cli.load_model(model_path)
    validate_model(model)
    example_count = model.spec.total.resolved()
    targets = [normalize_target(target) for target in model.spec.targets]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ("example_count", "target", "run", "elapsed_seconds")
    with output_path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
        writer.writeheader()
        csv_file.flush()

        for target in targets:
            for run_number in range(1, runs + 1):
                clear_database(model, target)
                dataset = generate_dataset_streaming(
                    model,
                    seed=42,
                    batch_size=500,
                )

                start = time.perf_counter()
                if target == "MongoDB":
                    run_against_mongo(
                        model,
                        dataset,
                        uri=cli.MONGO_URI,
                        db_name=cli.MONGO_DB_NAME,
                        add_index=model.spec.add_index,
                        clear_existing=False,
                    )
                else:
                    cli.EXPORTERS[target]["to_db"](
                        model,
                        dataset,
                        model.spec.add_index,
                    )
                elapsed = time.perf_counter() - start

                writer.writerow({
                    "example_count": example_count,
                    "target": target,
                    "run": run_number,
                    "elapsed_seconds": f"{elapsed:.6f}",
                })
                csv_file.flush()
                print(
                    f"{target}: {example_count:,} examples, "
                    f"run {run_number}/{runs}, {elapsed:.4f}s"
                )


def main():
    if RUNS < 1:
        raise ValueError("RUNS must be at least 1")
    test_cases = sorted((cli.PROJECT_ROOT / "examples").glob("test_case*neo.gg"))
    if not test_cases:
        raise FileNotFoundError(
            f"No test_case files ending with 'neo.gg' found in {cli.PROJECT_ROOT / 'examples'}"
        )

    results_dir = cli.PROJECT_ROOT / "results"
    for model_path in test_cases:
        output_path = results_dir / model_path.with_suffix(".csv").name
        run_benchmarks(model_path, output_path, runs=RUNS)
        print(f"Results saved to {output_path}")


if __name__ == "__main__":
    main()

    #py benchmark_db.py
