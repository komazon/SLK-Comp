/*
 * C replacement for NeoLogin.
 * Account file format: username|password|role/n (one record per line),
 * stored at /etc/users.db using SILK OS's /n line separator.
 */

string login_role;

static int same(string left, string right)
{
    return strcmp(left, right) == 0;
}

static int account_matches(string database, string wanted_name,
                           string wanted_password)
{
    string name;
    string password;
    string role;
    string part;
    int field;
    int i;

    name = "";
    password = "";
    role = "";
    field = 0;
    i = 1;
    while (i <= strlen(database)) {
        part = substr(i, database);
        if (part == "|") {
            field = field + 1;
        } else if (part == "/" && substr(i + 1, database) == "n") {
            if (field == 2 && name == wanted_name && password == wanted_password) {
                login_role = role;
                return 1;
            }
            name = "";
            password = "";
            role = "";
            field = 0;
            i = i + 1;
        } else if (field == 0) {
            name = name + part;
        } else if (field == 1) {
            password = password + part;
        } else {
            role = role + part;
        }
        i = i + 1;
    }
    if (field == 2 && name == wanted_name && password == wanted_password) {
        login_role = role;
        return 1;
    }
    return 0;
}

int main(void)
{
    string database;
    string username;
    string password;
    int attempt;

    database = readfile("/etc/users.db");
    attempt = 0;
    while (attempt < 3) {
        print("SILK OS login");
        print("User name:");
        input(username);
        print("Password:");
        input(password);

        if (account_matches(database, username, password)) {
            print("Login successful");
            mkf("/etc", "session.db");
            wfile("/etc/session.db", username + "|" + login_role + "/" + "n");
            prog("silk_shell.silk");
            return 0;
        }
        print("Invalid user name or password");
        attempt = attempt + 1;
    }
    exit();
    return 0;
}
