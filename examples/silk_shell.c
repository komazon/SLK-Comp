/*
 * First C replacement for the SILK OS command dispatcher.
 * The shell keeps its command loop in C and delegates filesystem primitives
 * to the existing SILK OS ABI. See the README for commands not migrated yet.
 */

static int same(string left, string right)
{
    return strcmp(left, right) == 0;
}

static void show_help(void)
{
    print("C shell commands:");
    print("help, echo, clear, about");
    print("pwd, ls [path], cd path");
    print("mkdir name, touch name, rm path");
    print("cat path, cp source destination, run program.silk");
    print("kuminote, login, exit, shutdown");
}

static void run_command(string command, string first, string rest)
{
    string data;
    string destination;

    if (same(command, "help")) {
        show_help();
    } else if (same(command, "echo")) {
        if (rest == "") print(first);
        else print(first + " " + rest);
    } else if (same(command, "clear")) {
        clear();
    } else if (same(command, "about")) {
        print("SILK OS C command shell");
        print("C command dispatcher migration in progress");
    } else if (same(command, "pwd")) {
        print(pwd());
    } else if (same(command, "ls")) {
        if (first == "") print(ls(pwd()));
        else print(ls(first));
    } else if (same(command, "cd")) {
        if (first == "") print("usage: cd path");
        else cd(first);
    } else if (same(command, "mkdir")) {
        if (first == "") print("usage: mkdir name");
        else mkdir(pwd(), first);
    } else if (same(command, "touch")) {
        if (first == "") print("usage: touch name");
        else mkf(pwd(), first);
    } else if (same(command, "rm")) {
        if (first == "") print("usage: rm path");
        else rm(first);
    } else if (same(command, "cat")) {
        if (first == "") print("usage: cat path");
        else {
            data = readfile(first);
            print(data);
        }
    } else if (same(command, "cp")) {
        if (first == "" || rest == "") {
            print("usage: cp source destination");
        } else {
            destination = rest;
            data = readfile(first);
            wfile(destination, data);
        }
    } else if (same(command, "run")) {
        if (first == "") print("usage: run program.silk");
        else prog(first);
    } else if (same(command, "kuminote")) {
        prog("kuminote.silk");
    } else if (same(command, "login")) {
        wfile("/etc/session.db", "");
        prog("neologin.silk");
    } else if (same(command, "exit")) {
        wfile("/etc/session.db", "");
        prog("neologin.silk");
    } else if (same(command, "shutdown")) {
        wfile("/etc/session.db", "");
        exit();
    } else if (same(command, "newuser")) {
        print("authentication is still handled by the OS login procedure");
    } else if (command == "") {
        return;
    } else {
        print("unknown command: " + command);
    }
}

int main(void)
{
    string session;
    string line;
    string command;
    string first;
    string rest;
    string part;
    int i;
    int mode;

    session = readfile("/etc/session.db");
    if (session == "") {
        prog("neologin.silk");
        return 0;
    }

    while (1) {
        print("SILK> ");
        input(line);
        command = "";
        first = "";
        rest = "";
        mode = 0;
        i = 1;
        while (i <= strlen(line)) {
            part = substr(i, line);
            if (part == " ") {
                if (mode == 0 && command != "") mode = 1;
                else if (mode == 1 && first != "") mode = 2;
                else if (mode == 2 && rest != "") rest = rest + " ";
            } else if (mode == 0) {
                command = command + part;
            } else if (mode == 1) {
                first = first + part;
            } else {
                rest = rest + part;
            }
            i = i + 1;
        }
        run_command(command, first, rest);
    }
    return 0;
}
