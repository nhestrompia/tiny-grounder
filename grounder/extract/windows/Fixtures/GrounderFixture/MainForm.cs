using System.ComponentModel;
using System.Drawing;
using System.Windows.Forms;

namespace GrounderFixture;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        ApplicationConfiguration.Initialize();
        Application.Run(new MainForm());
    }
}

internal sealed class MainForm : Form
{
    private readonly TextBox textField;
    private readonly CheckBox checkbox;
    private readonly RadioButton radioAlpha;
    private readonly RadioButton radioBeta;
    private readonly ComboBox popup;
    private readonly TreeView outline;
    private readonly ListView rows;
    private readonly TrackBar slider;
    private readonly DateTimePicker datePicker;
    private readonly ListBox dragSource;
    private readonly ListBox dragTarget;
    private readonly Label statusLabel;

    public MainForm()
    {
        Text = "GrounderFixture";
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(700, 760);
        FormBorderStyle = FormBorderStyle.Sizable;
        MaximizeBox = true;
        MinimizeBox = true;

        var menu = new MenuStrip();
        var fixtureMenu = new ToolStripMenuItem("Fixture");
        var markReady = new ToolStripMenuItem("Mark Ready");
        markReady.Click += (_, _) => MarkReady();
        var openSheet = new ToolStripMenuItem("Open Fixture Sheet");
        openSheet.Click += (_, _) => OpenFixtureSheet();
        fixtureMenu.DropDownItems.Add(markReady);
        fixtureMenu.DropDownItems.Add(openSheet);
        menu.Items.Add(fixtureMenu);
        MainMenuStrip = menu;
        Controls.Add(menu);

        var layout = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            Padding = new Padding(16, 30, 16, 16),
            ColumnCount = 1,
            RowCount = 12,
            AutoSize = false,
        };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
        Controls.Add(layout);
        layout.BringToFront();
        menu.BringToFront();

        layout.Controls.Add(new Label { Text = "Text input", AutoSize = true }, 0, 0);
        textField = new TextBox
        {
            AccessibleName = "Fixture text",
            AccessibleDescription = "Editable fixture text field",
            Width = 300,
            Dock = DockStyle.Left,
        };
        layout.Controls.Add(textField, 0, 1);

        checkbox = new CheckBox
        {
            Text = "Enable fixture mode",
            AccessibleName = "Enable fixture mode",
            AutoSize = true,
        };
        layout.Controls.Add(checkbox, 0, 2);

        radioAlpha = new RadioButton
        {
            Text = "Choice Alpha",
            AccessibleName = "Choice Alpha",
            Checked = true,
            AutoSize = true,
        };
        radioBeta = new RadioButton
        {
            Text = "Choice Beta",
            AccessibleName = "Choice Beta",
            AutoSize = true,
        };
        var radioPanel = new FlowLayoutPanel
        {
            AutoSize = true,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
        };
        radioPanel.Controls.Add(radioAlpha);
        radioPanel.Controls.Add(radioBeta);
        layout.Controls.Add(radioPanel, 0, 3);

        layout.Controls.Add(new Label { Text = "Popup", AutoSize = true }, 0, 4);
        popup = new ComboBox
        {
            AccessibleName = "Fixture popup",
            DropDownStyle = ComboBoxStyle.DropDownList,
            Width = 220,
        };
        popup.Items.AddRange(new object[] { "Popup One", "Popup Two", "Popup Three" });
        popup.SelectedIndex = 0;
        layout.Controls.Add(popup, 0, 5);

        layout.Controls.Add(new Label { Text = "Expandable outline", AutoSize = true }, 0, 6);
        outline = new TreeView
        {
            AccessibleName = "Fixture outline",
            Dock = DockStyle.Fill,
            Height = 120,
        };
        var parent = new TreeNode("Fixture parent");
        parent.Nodes.Add(new TreeNode("Fixture child one"));
        parent.Nodes.Add(new TreeNode("Fixture child two"));
        outline.Nodes.Add(parent);
        outline.Nodes.Add(new TreeNode("Fixture sibling"));
        layout.Controls.Add(outline, 0, 7);

        layout.Controls.Add(new Label { Text = "50-row table", AutoSize = true }, 0, 8);
        rows = new ListView
        {
            AccessibleName = "Fixture rows",
            View = View.Details,
            FullRowSelect = true,
            MultiSelect = false,
            GridLines = true,
            Dock = DockStyle.Fill,
            Height = 180,
        };
        rows.Columns.Add("Name", 300);
        rows.Columns.Add("Value", 160);
        for (var index = 1; index <= 50; index++)
        {
            var item = new ListViewItem($"Fixture row {index}");
            item.SubItems.Add(index.ToString());
            rows.Items.Add(item);
        }
        layout.Controls.Add(rows, 0, 9);

        var tabs = new TabControl
        {
            AccessibleName = "Fixture tabs",
            Dock = DockStyle.Fill,
            Height = 150,
        };
        var generalTab = new TabPage("General");
        var advancedTab = new TabPage("Advanced");
        var bigListTab = new TabPage("Big List");
        tabs.TabPages.Add(generalTab);
        tabs.TabPages.Add(advancedTab);
        tabs.TabPages.Add(bigListTab);

        var bigList = new ListView
        {
            AccessibleName = "Fixture big rows",
            View = View.Details,
            FullRowSelect = true,
            MultiSelect = false,
            GridLines = true,
            Dock = DockStyle.Fill,
        };
        bigList.Columns.Add("Name", 180);
        bigList.Columns.Add("Size", 90);
        bigList.Columns.Add("Modified", 130);
        var sortKeys = new List<(string Name, int Size, string Modified)>();
        for (var index = 1; index <= 500; index++)
        {
            // Arithmetic hashing instead of Random: the values look scattered but are exactly
            // reproducible outside the fixture, which keeps benchmark ground truth computable.
            var size = 40 + (index * 7919) % 9600;
            var month = 1 + (index * 5) % 12;
            var day = 1 + (index * 11) % 28;
            var hour = 8 + (index * 3) % 10;
            var minute = (index * 17) % 60;
            var modified = new DateTime(2026, month, day, hour, minute, 0);
            sortKeys.Add(($"artifact-{index:D3}.dat", size, modified.ToString("yyyy-MM-dd HH:mm")));
        }
        foreach (var entry in sortKeys)
        {
            var item = new ListViewItem(entry.Name);
            item.SubItems.Add(entry.Size.ToString());
            item.SubItems.Add(entry.Modified);
            item.Tag = entry;
            bigList.Items.Add(item);
        }
        var sortAscending = true;
        var sortColumn = -1;
        bigList.ColumnClick += (sender, args) =>
        {
            // Mirror Explorer semantics: clicking a column header sorts the rows in place, and a
            // repeated click on the same column flips direction.
            sortAscending = args.Column == sortColumn ? !sortAscending : true;
            sortColumn = args.Column;
            bigList.ListViewItemSorter = new BigListComparer(args.Column, sortAscending);
            bigList.Sort();
        };
        bigListTab.Controls.Add(bigList);

        var generalPanel = new FlowLayoutPanel
        {
            Dock = DockStyle.Fill,
            FlowDirection = FlowDirection.TopDown,
            WrapContents = false,
            Padding = new Padding(8),
        };
        slider = new TrackBar
        {
            AccessibleName = "Fixture slider",
            Minimum = 0,
            Maximum = 100,
            Value = 20,
            TickFrequency = 10,
            Width = 240,
        };
        datePicker = new DateTimePicker
        {
            AccessibleName = "Fixture date",
            Format = DateTimePickerFormat.Short,
            Value = new DateTime(2026, 1, 15),
            Width = 150,
        };
        generalPanel.Controls.Add(new Label { Text = "Slider", AutoSize = true });
        generalPanel.Controls.Add(slider);
        generalPanel.Controls.Add(new Label { Text = "Date", AutoSize = true });
        generalPanel.Controls.Add(datePicker);
        generalTab.Controls.Add(generalPanel);

        var advancedPanel = new FlowLayoutPanel
        {
            Dock = DockStyle.Fill,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
            Padding = new Padding(8),
        };
        dragSource = new ListBox
        {
            AccessibleName = "Fixture drag source",
            Width = 150,
            Height = 82,
        };
        dragSource.Items.AddRange(new object[] { "Orbit token", "Comet token" });
        dragTarget = new ListBox
        {
            AccessibleName = "Fixture drag target",
            Width = 150,
            Height = 82,
            AllowDrop = true,
        };
        dragSource.MouseDown += (_, args) =>
        {
            var index = dragSource.IndexFromPoint(args.Location);
            if (index >= 0)
            {
                dragSource.SelectedIndex = index;
                dragSource.DoDragDrop(dragSource.Items[index], DragDropEffects.Move);
            }
        };
        dragTarget.DragEnter += (_, args) =>
        {
            args.Effect = args.Data?.GetDataPresent(DataFormats.StringFormat) == true ? DragDropEffects.Move : DragDropEffects.None;
        };
        dragTarget.DragDrop += (_, args) =>
        {
            if (args.Data?.GetData(DataFormats.StringFormat) is string text)
            {
                dragTarget.Items.Add(text);
                dragSource.Items.Remove(text);
                statusLabel.Text = "Status: dropped";
            }
        };
        var contextMenu = new ContextMenuStrip();
        var markContext = new ToolStripMenuItem("Mark Context");
        markContext.Click += (_, _) => MarkContext();
        contextMenu.Items.Add(markContext);
        var contextLabel = new Label
        {
            Text = "Context target",
            AccessibleName = "Context target",
            AutoSize = true,
            Padding = new Padding(18, 28, 0, 0),
            ContextMenuStrip = contextMenu,
        };
        advancedPanel.Controls.Add(dragSource);
        advancedPanel.Controls.Add(dragTarget);
        advancedPanel.Controls.Add(contextLabel);
        advancedTab.Controls.Add(advancedPanel);
        layout.Controls.Add(tabs, 0, 10);

        var bottomPanel = new FlowLayoutPanel
        {
            Dock = DockStyle.Fill,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
            AutoSize = true,
        };
        var sheetButton = new Button
        {
            Text = "Open Fixture Sheet",
            AccessibleName = "Open Fixture Sheet",
            AutoSize = true,
        };
        sheetButton.Click += (_, _) => OpenFixtureSheet();
        bottomPanel.Controls.Add(sheetButton);
        statusLabel = new Label
        {
            Text = "Status: initial",
            AccessibleName = "Fixture status",
            AutoSize = true,
            Padding = new Padding(16, 7, 0, 0),
        };
        bottomPanel.Controls.Add(statusLabel);
        layout.Controls.Add(bottomPanel, 0, 11);

        for (var row = 0; row < layout.RowCount; row++)
        {
            layout.RowStyles.Add(new RowStyle(row is 7 or 9 ? SizeType.Percent : SizeType.AutoSize, row is 7 or 9 ? 50F : 0F));
        }

        AcceptButton = null;
        CancelButton = null;
        Shown += (_, _) => textField.Focus();
    }

    private void MarkReady()
    {
        statusLabel.Text = "Status: ready";
    }

    private void MarkContext()
    {
        statusLabel.Text = "Status: context";
    }

    private void OpenFixtureSheet()
    {
        using var dialog = new Form
        {
            Text = "Fixture Modal Sheet",
            StartPosition = FormStartPosition.CenterParent,
            ClientSize = new Size(330, 145),
            FormBorderStyle = FormBorderStyle.FixedDialog,
            MaximizeBox = false,
            MinimizeBox = false,
            ShowInTaskbar = false,
        };
        var label = new Label
        {
            Text = "Fixture modal sheet",
            AutoSize = true,
            Location = new Point(82, 28),
        };
        var close = new Button
        {
            Text = "Close Sheet",
            AccessibleName = "Close Sheet",
            AutoSize = true,
            Location = new Point(112, 72),
            DialogResult = DialogResult.OK,
        };
        dialog.Controls.Add(label);
        dialog.Controls.Add(close);
        dialog.AcceptButton = close;
        dialog.ShowDialog(this);
        statusLabel.Text = "Status: sheet closed";
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        statusLabel.Text = "Status: closing";
        base.OnClosing(e);
    }
}

internal sealed class BigListComparer : System.Collections.IComparer
{
    private readonly int column;
    private readonly bool ascending;

    public BigListComparer(int column, bool ascending)
    {
        this.column = column;
        this.ascending = ascending;
    }

    public int Compare(object? left, object? right)
    {
        if (left is not ListViewItem a || right is not ListViewItem b)
        {
            return 0;
        }
        var result = 0;
        if (column == 1 && int.TryParse(a.SubItems[1].Text, out var sizeA) && int.TryParse(b.SubItems[1].Text, out var sizeB))
        {
            result = sizeA.CompareTo(sizeB);
        }
        else if (column == 2 && DateTime.TryParse(a.SubItems[2].Text, out var dateA) && DateTime.TryParse(b.SubItems[2].Text, out var dateB))
        {
            result = dateA.CompareTo(dateB);
        }
        else
        {
            result = string.CompareOrdinal(a.SubItems[column].Text, b.SubItems[column].Text);
        }
        return ascending ? result : -result;
    }
}
