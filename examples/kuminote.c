/* Line-oriented C editor for SILK OS files. */

static string read_lines(void)
{
    string line;
    string result;
    string separator;

    result = "";
    separator = "/";
    separator = separator + "n";
    print("Enter text one line at a time. A single dot ends input.");
    input(line);
    while (line != ".") {
        result = result + line + separator;
        input(line);
    }
    return result;
}

static int ends_with_newline(string source)
{
    int length;
    length = strlen(source);
    if (length < 2) return 0;
    return substr(length - 1, source) == "/" &&
           substr(length, source) == "n";
}

static string change_line(string source, int wanted, string replacement,
                          int remove_line)
{
    string result;
    string current;
    string part;
    string separator;
    int line_number;
    int i;

    result = "";
    current = "";
    separator = "/";
    separator = separator + "n";
    line_number = 1;
    i = 1;
    while (i <= strlen(source)) {
        part = substr(i, source);
        if (part == "/" && substr(i + 1, source) == "n") {
            if (line_number == wanted) {
                if (!remove_line) result = result + replacement + separator;
            } else {
                result = result + current + separator;
            }
            current = "";
            line_number = line_number + 1;
            i = i + 1;
        } else {
            current = current + part;
        }
        i = i + 1;
    }
    if (current != "") {
        if (line_number == wanted) {
            if (!remove_line) result = result + replacement + separator;
        } else {
            result = result + current + separator;
        }
    }
    return result;
}

static void print_lines(string source)
{
    string current;
    string part;
    int line_number;
    int i;

    current = "";
    line_number = 1;
    i = 1;
    while (i <= strlen(source)) {
        part = substr(i, source);
        if (part == "/" && substr(i + 1, source) == "n") {
            print(line_number);
            print(current);
            current = "";
            line_number = line_number + 1;
            i = i + 1;
        } else {
            current = current + part;
        }
        i = i + 1;
    }
    if (current != "") {
        print(line_number);
        print(current);
    }
}

int main(void)
{
    string path;
    string buffer;
    string command;
    string answer;
    int dirty;
    int line_number;

    print("KumiNote C - line editor");
    print("File path:");
    input(path);
    if (path == "") return 0;

    buffer = readfile(path);
    dirty = 0;
    print("Commands: p print, a append, e edit line, x delete line");
    print("r replace all, d clear, w save, q quit, wq save and quit");
    print_lines(buffer);
    while (1) {
        print("kuminote>");
        input(command);
        if (command == "p") {
            print_lines(buffer);
        } else if (command == "a") {
            if (buffer != "" && !ends_with_newline(buffer)) {
                buffer = buffer + "/" + "n";
            }
            buffer = buffer + read_lines();
            dirty = 1;
        } else if (command == "r") {
            buffer = read_lines();
            dirty = 1;
        } else if (command == "e") {
            print("Line number:");
            input(line_number);
            print("Replacement text:");
            input(answer);
            buffer = change_line(buffer, line_number, answer, 0);
            dirty = 1;
        } else if (command == "x") {
            print("Line number:");
            input(line_number);
            buffer = change_line(buffer, line_number, "", 1);
            dirty = 1;
        } else if (command == "d") {
            buffer = "";
            dirty = 1;
        } else if (command == "w") {
            wfile(path, buffer);
            dirty = 0;
            print("Saved");
        } else if (command == "q") {
            if (dirty) {
                print("Unsaved changes. Save before quitting? y/n");
                input(answer);
                if (answer == "y" || answer == "Y") wfile(path, buffer);
            }
            return 0;
        } else if (command == "wq") {
            wfile(path, buffer);
            return 0;
        } else {
            print("Unknown editor command");
        }
    }
    return 0;
}
