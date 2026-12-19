import { Component } from '@angular/core';
import { RouterLink } from '@angular/router';

import { LEGAL } from '../../../core/legal';
import { ShellComponent } from '../../../layout/shell/shell.component';

@Component({
  selector: 'app-data-deletion',
  imports: [ShellComponent, RouterLink],
  templateUrl: './data-deletion.component.html',
  styleUrl: '../legal.scss',
})
export class DataDeletionComponent {
  readonly legal = LEGAL;
}
