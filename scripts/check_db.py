from sqlalchemy import text

from app.db.session import engine


def main():
    try:
        with engine.connect() as connection:
            result = connection.execute(text("SELECT version()"))
            print("Підключення до PostgreSQL успішне!")
            print(result.scalar())
    except Exception as error:
        print("Не вдалося підключитися до PostgreSQL.")
        print(f"Тип помилки: {type(error).__name__}")
        print(error)
        raise


if __name__ == "__main__":
    main()
