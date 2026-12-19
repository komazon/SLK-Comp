#include "silk_gui.h"

int main(void)
{
    char name[32];
    char choice[8];

    clear();
    silk_gui_window(-190, 140, 380, 280, "SILK DESKTOP", 0xFFFFFF);
    silk_gui_text(-172, 105, "PROGRAM MANAGER", 0x000000);
    silk_gui_button(-160, 70, 120, 28, "FILE MANAGER");
    silk_gui_button(-30, 70, 120, 28, "ACCESSORIES");
    silk_gui_button(100, 70, 80, 28, "EXIT");
    silk_gui_text(-160, 5, "ENTER YOUR NAME:", 0x000000);

    silk_gui_readline(name, 32);
    silk_gui_fill(-160, -10, 240, 12, 0xFFFFFF);
    silk_gui_text(-158, -11, name, 0x000000);

    silk_gui_text(-160, -45, "OPEN 1/2/3 OR Q:", 0x000000);
    silk_gui_readline(choice, 8);
    silk_gui_fill(-160, -62, 300, 12, 0xC0C0C0);
    if (choice[0] == '1')
        silk_gui_text(-158, -63, "FILE MANAGER SELECTED", 0x000000);
    else if (choice[0] == '2')
        silk_gui_text(-158, -63, "ACCESSORIES SELECTED", 0x000000);
    else if (choice[0] == '3' || choice[0] == 'q' || choice[0] == 'Q')
        silk_gui_text(-158, -63, "GOODBYE", 0x000000);
    else
        silk_gui_text(-158, -63, "UNKNOWN MENU ITEM", 0x000000);

    while (!silk_gui_key_available()) wait(0.05);
    silk_gui_get_key();
    return 0;
}
